"""Daily list of AutoCount items that need auto-sync (#546 rows 3, 82, 84 to 86, 94 to 96, 98, 99, 103, 105 and 106). Read-only.

Stock goes from AutoCount to the web shops through the plugin Unicart+ (SiteGiant), and only for items on
the plugin's auto-sync list. An item whose shop side was made before its AutoCount side stays off that list
until a person ticks it, and the shops show it as sold out. This job reads AutoCount once a day and tells:

* in_stock   linked to SiteGiant, stock at a place that the shops sell from, not on auto-sync: sold out in the shops
             by mistake;
* no_stock   the same without stock at those places: a number, and the new ones by name;
* no_item    in SiteGiant, but no AutoCount item has that code: a number, and the new ones by name. A code with a space
             in front is told apart: it has to be corrected in SiteGiant, never imported;
* switched_off  like in_stock and no_stock, but Auto Sync is off on the item card: on purpose, or by mistake. Counted,
             never asked for, and named once when it has stock for the shops;
* missing_place  on auto-sync, but SiteGiant does not have the product in the warehouse of a place where it has stock, so
             it refuses the stock there. Judged by the warehouses in the plugin's product list, never by its log, which
             keeps old refusals;
* wrong_link the newest order line of a shop option has the SKU of one AutoCount item, and SiteGiant took another. The
             same goods under another code are only counted. When no order line can be read, the job says so;
* places     a place that the shops sell from is gone from the plugin's table, or new in it: only stock there counts;
* goods      consignment stock counts in another way than in the last email: none left at all, or a place leaves it out;
* source     whether the plugin's own list of SiteGiant products (iSKUs) in AutoCount can be trusted today. When it is
             older than the newest item or than rule.source_max_age_days, when nobody can tell its age, when it is
             empty or clearly shorter than in the last days, or when clearly more items on auto-sync have no product in
             it, the job says that it cannot know and asks for a refresh. It never says "nothing missing" from such a
             list.

Products drop out of the plugin's list for hours and come back. So an open item that is not in it today stays open,
marked so. It is solved when it is on auto-sync, inactive, or without stock at the places that the shops sell from.

Safety contract (docs/autocount2-automation/auto_sync_list_runbook.md):

* Read-only: fixed SELECT texts, pinned by SHA-256 in the tests and shown by `check-settings`. No AutoCount
  sign-in and no write to any table, the plugin's least of all: the tick is made in Unicart+ by a person.
* Settings checks, login check (never sa), connection, lock file, file writer and email POST are the hourly
  stock export's own (autocount_stock_balance_hourly), unchanged. SQL Server shows this job under that
  export's application name.
* A failed run changes neither the list nor the memory: the last good list stays, with its date. The status
  file says that the run failed, and the daily health check reads it.
* Email (off by default): one xb.ac2.auto_sync_list_email.v1 event to an n8n webhook, only when there is something
  to tell. An item counts as told only after the email was sent.

pyodbc is imported only inside the export's SqlServerSource, so the tests run without it.
"""

import argparse
import copy
import hashlib
import http.client
import json
import re
import sys
import time
import uuid
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
for folder in (SCRIPT_DIR.parent / "autocount-item-poster", SCRIPT_DIR):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

import autocount_stock_balance_hourly as stock  # noqa: E402
import xb_item_rows  # noqa: E402 - only its rule that says when two codes are the same item
from autocount_stock_extract import sanitize_error  # noqa: E402

ConfigError = stock.ConfigError
RunFailure = stock.RunFailure

JOB = "auto_sync_list"
EXIT_OK = 0
EXIT_FAILED = 1

LIST_NAME = "auto_sync_list.json"
LIST_SCHEMA = "xb.ac2.auto_sync_list.v1"
STATUS_NAME = stock.LAST_RUN_STATUS_NAME
STATUS_SCHEMA = "xb.ac2.auto_sync_list_status.v1"
STATE_NAME = "auto_sync_state.json"
STATE_SCHEMA = "xb.ac2.auto_sync_state.v1"
EVENT_SCHEMA = "xb.ac2.auto_sync_list_email.v1"
EVENT_NAME = "ac2_auto_sync_list"
USER_AGENT = "xb-ac2-auto-sync-list/1"

CODE_OK = "ok"
FAILURE_EMPTY = "source_empty"
FAILURE_STATE = "state_unreadable"
FAILURE_DELIVERY = "delivery_failed"
FAILURE_CLASSES = (
    stock.FAILURE_CONFIG, stock.FAILURE_TIMEZONE, stock.FAILURE_ALREADY_RUNNING, stock.FAILURE_STALE_LOCK,
    stock.FAILURE_IDENTITY, stock.FAILURE_CREDENTIAL, stock.FAILURE_LOCK_TIMEOUT, stock.FAILURE_UOM,
    stock.FAILURE_SOURCE, FAILURE_EMPTY, FAILURE_STATE, stock.FAILURE_WRITE, FAILURE_DELIVERY, stock.FAILURE_INTERNAL,
)

# What happened to the email. Every value but the first two means that something was not told.
EMAIL_SENT = "sent"
EMAIL_NOTHING = "nothing_to_tell"
EMAIL_DISABLED = "disabled"
EMAIL_NO_SEND = "no_send"
EMAIL_FAILED = "send_failed"
EMAIL_NOT_SIGNED = "secret_unavailable"
EMAIL_ERROR = "error"
EMAIL_RUN_FAILED = "run_failed"
EMAIL_CODES = (
    EMAIL_SENT, EMAIL_NOTHING, EMAIL_DISABLED, EMAIL_NO_SEND, EMAIL_FAILED, EMAIL_NOT_SIGNED, EMAIL_ERROR, EMAIL_RUN_FAILED,
)

IN_STOCK, NO_STOCK, NO_ITEM = STATUS_PARTS = ("in_stock", "no_stock", "no_item")  # the health check reads these three
SWITCHED_OFF, MISSING_PLACE = "switched_off", "missing_place"
PARTS = STATUS_PARTS + (SWITCHED_OFF, MISSING_PLACE)
TODO_TICK, TODO_IMPORT, TODO_CODE, TODO_CARD, TODO_PLACE, TODO_LINK = (
    "tick_auto_sync", "import_item", "correct_code", "check_item_card", "add_to_place", "check_link")
SOURCE_FRESH, SOURCE_OLD, SOURCE_UNKNOWN = SOURCE_STATES = ("fresh", "old", "unknown")
OLD_REASONS = OLDER_THAN_ITEM, OLDER_THAN_LIMIT = ("older_than_newest_item", "older_than_limit")
UNKNOWN_REASONS = NO_WRITE_TIME, LIST_EMPTY, LIST_FELL, PRODUCTS_MISSING, NO_WAREHOUSES = (
    "no_write_time", "list_empty", "list_fell", "products_missing", "no_warehouses")
SOURCE_REASONS = OLD_REASONS + UNKNOWN_REASONS
ORDERS_UNREAD = "orders_unread"  # not about the plugin's list: wrong links cannot be known
COUNT_DAYS = 7  # a fall or a rise is measured against the best count of this many days before, or the newest one there is
GOODS_CHANGES = GOODS_EMPTY, GOODS_BACK, GOODS_OUT, GOODS_IN = ("table_empty", "table_back", "place_out", "place_in")  # consignment stock

MAX_NAMED = 20  # rows per table in the email (the sender's limit is 25, and up to two rows count the rest)
# With every table full the email must stay under the sender's size limit, or it goes out without its tables.
MAX_FEW = 10  # rows of a rare table: switched off on the card
MAX_PLACES, MAX_SHOPS = 5, 3  # a handful of places, three shops
MAX_MISSING, MAX_LINKS, MAX_SPACE = 12, 5, 4  # these share one table: what has to be corrected in SiteGiant
ORDER_DAYS = 30  # how far back the order lines are read
ORDER_GAP_DAYS = 3  # orders come in every day: without one that can be read for so long, nobody can know about wrong links
ORDER_SAMPLE = 3  # a shop with so many lines in those days and none that can be read is not read at all
MAX_TEXT = 200
MINUTE = "%Y-%m-%dT%H:%M"
TIME_RE = re.compile(r"\A([01]\d|2[0-3]):([0-5]\d)\Z")

# ---------------------------------------------------------------------------------------------
# SQL. Fixed strings without any parameter. Stock comes from the hourly export's own balance read.
# ---------------------------------------------------------------------------------------------

ITEM_QUERY = """SELECT
    i.ItemCode,
    i.Description,
    i.UDF_StockColour AS StockColour,
    i.UDF_StockSize AS StockSize,
    i.IsActive,
    i.StockControl,
    i.CreatedTimeStamp,
    i.ItemBrand,
    i.ItemClass,
    i.Desc2,
    i.UDF_StockGender AS StockGender
FROM dbo.Item AS i"""
# The SiteGiant products that the plugin knows, each with the ids of the warehouses that it is set up in, as "1,2".
# Value also holds a cost price: only the name and those ids are ever read from it. One read, so that a refresh in
# between cannot give a product without its warehouses.
LINK_QUERY = (
    "SELECT s.iSKU, s.IsKit, CASE WHEN ISJSON(s.Value) = 1 THEN JSON_VALUE(s.Value, '$.item_name') END AS ItemName, "
    "(SELECT STRING_AGG(w.Id, ',') FROM OPENJSON(CASE WHEN ISJSON(s.Value) = 1 THEN s.Value END, '$.warehouses') "
    "WITH (Id nvarchar(20) '$.warehouse_id') AS w) AS Warehouses "
    "FROM dbo.TD_SG_ISku AS s"
)
AUTO_SYNC_QUERY = "SELECT a.ItemCode, a.IsActive FROM dbo.TD_SG_AutoSyncItem AS a"
# The field Auto Sync on the item card, one row per unit. It is not the plugin's list: only a change of it on the card
# makes a row there.
CARD_QUERY = "SELECT u.ItemCode, u.UDF_AutoSync AS AutoSync FROM dbo.ItemUOM AS u"
# The places whose stock the plugin sends to the shops, whether it sends the supplier goods there too, and the
# SiteGiant warehouse that each one is.
ONLINE_PLACE_QUERY = (
    "SELECT o.Location, o.IncludeConsignmentQty AS SupplierGoods, o.SGLiteWarehouseId AS WarehouseId, l.Description AS LocationDescription "
    "FROM dbo.TD_SG_OnlineLocation AS o LEFT JOIN dbo.Location AS l ON l.Location = o.Location"
)
# Supplier goods (consignment). AutoCount keeps what stands with us as a balance below 0.
SUPPLIER_STOCK_QUERY = "SELECT c.ItemCode, c.Location, c.BalQty FROM dbo.CSGNItemBalQty AS c"
# The plugin keeps no date with its products, so SQL Server itself says when that table was last written, on the
# server's clock like CreatedTimeStamp. It forgets this when it restarts.
LINK_WRITTEN_QUERY = (
    "SELECT MAX(u.last_user_update) AS LastWritten FROM sys.dm_db_index_usage_stats AS u "
    "WHERE u.database_id = DB_ID() AND u.object_id = OBJECT_ID(N'dbo.TD_SG_ISku')"
)
# The lines of the shops' orders: the shop's own SKU beside the product that SiteGiant took. Value also holds the customer
# and the prices: only these two codes and the word for a cancelled line are ever read from it. SiteGiant does not mark the
# lines of a cancelled order, nor the order of a cancelled line, so both are asked. An order that cannot be read still
# gives one row, without codes, so that it is seen.
ORDER_LINE_QUERY = (
    "SELECT RTRIM(c.ChannelName) AS Channel, o.OrderTime AS OrderedAt, p.ShopSku, p.LinkedSku, "
    "CASE WHEN o.OrderStatus = N'Cancelled' OR LOWER(p.LineCancelled) = N'true' THEN 1 ELSE 0 END AS Cancelled FROM dbo.TD_SG_SalesOrder AS o "
    "LEFT JOIN dbo.TD_SG_Channel AS c ON c.ChannelId = o.ChannelId "
    "OUTER APPLY OPENJSON(CASE WHEN ISJSON(o.Value) = 1 THEN o.Value END, '$.Products') "
    "WITH (ShopSku nvarchar(300) '$.product_sku', LinkedSku nvarchar(300) '$.isku', LineCancelled nvarchar(10) '$.is_cancelled') AS p "
    "WHERE o.OrderTime >= DATEADD(day, -%d, GETDATE())" % ORDER_DAYS
)
QUERIES = {
    "identity": stock.IDENTITY_QUERY, "sql_time": stock.SQL_TIME_QUERY, "balances": stock.BALANCE_QUERY,
    "multi_uom": stock.MULTI_UOM_QUERY, "items": ITEM_QUERY, "links": LINK_QUERY, "auto_sync": AUTO_SYNC_QUERY,
    "links_written": LINK_WRITTEN_QUERY, "online_places": ONLINE_PLACE_QUERY, "cards": CARD_QUERY,
    "supplier_stock": SUPPLIER_STOCK_QUERY, "order_lines": ORDER_LINE_QUERY,
}


def queries_sha256():
    return {name: stock.query_sha256(text) for name, text in sorted(QUERIES.items())}


# ---------------------------------------------------------------------------------------------
# Settings: this job's own few, the rest checked by the hourly export's validate_settings
# ---------------------------------------------------------------------------------------------

SETTING_KEYS = ("timezone", "schedule", "source", "identity", "read", "output", "rule", "alert")
OWN_KEYS = {"schedule": ("run_time", "logon_type"), "output": ("archive_root", "delivery_root"),
            "rule": ("source_max_age_days", "repeat_days", "clear_fall")}
# The hourly export knows these two; here they would do nothing.
UNUSED_KEYS = {"source": ("sync_registration_time_column",), "alert": ("repeat_hours",)}


def validate_settings(raw):
    """The complete settings, or ConfigError naming the setting (never its value)."""
    if not isinstance(raw, dict):
        raise ConfigError("settings must be a JSON object")
    unknown = [stock._safe_key(key) for key in sorted(set(raw) - set(SETTING_KEYS))]
    for section, value in raw.items():
        if section == "timezone" or section not in SETTING_KEYS:
            continue
        if not isinstance(value, dict):
            raise ConfigError("%s must be an object" % section)
        extra = set(value) - set(OWN_KEYS[section]) if section in OWN_KEYS else set(value) & set(UNUSED_KEYS.get(section, ()))
        unknown += ["%s.%s" % (section, stock._safe_key(key)) for key in sorted(extra)]
    if unknown:
        raise ConfigError("unknown setting(s): " + ", ".join(unknown))
    schedule = {"run_time": "06:55", "logon_type": "S4U", **raw.get("schedule", {})}
    if not isinstance(schedule["run_time"], str) or not TIME_RE.match(schedule["run_time"]):
        raise ConfigError("schedule.run_time must be HH:MM")
    rule = {"source_max_age_days": 7, "repeat_days": 7, "clear_fall": 10, **raw.get("rule", {})}
    stock._require_int(rule["source_max_age_days"], "rule.source_max_age_days", 1, 60)
    stock._require_int(rule["repeat_days"], "rule.repeat_days", 1, 60)
    stock._require_int(rule["clear_fall"], "rule.clear_fall", 1, 10000)
    if not raw.get("output", {}).get("delivery_root"):
        raise ConfigError("output.delivery_root is required")
    shared = {key: copy.deepcopy(raw[key]) for key in ("timezone", "source", "identity", "read", "output", "alert") if key in raw}
    shared["schedule"] = {"logon_type": schedule["logon_type"]}
    return {"schedule": schedule, "rule": rule, "stock": stock.validate_settings(shared)}


def settings_sha256(settings):
    return hashlib.sha256(json.dumps(settings, sort_keys=True).encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------------------------


def read_written(session):
    """When the plugin's list was last written. None when SQL Server does not say, or does not let this login ask."""
    try:
        return session._fetch_dicts(LINK_WRITTEN_QUERY)[0]["LastWritten"]
    except stock.SourceReadError:
        return None


def read_book(source, settings, environ=None, sleep=time.sleep):
    """Login check, then every read on that one connection. A lock timeout tries again."""
    read = settings["stock"]["read"]
    for attempt in range(1, read["max_attempts"] + 1):
        if attempt > 1:
            sleep(read["retry_backoff_seconds"])
        try:
            with source.open_session() as session:
                stock.check_identity(session.read_identity(), settings["stock"], environ)
                book = {
                    "now": session.read_sql_time().replace(tzinfo=None),
                    # The write time first: a refresh during the read must not make the older rows look new.
                    "links_written": read_written(session),
                    "links": session._fetch_dicts(LINK_QUERY),
                    "auto_sync": [row["ItemCode"] for row in session._fetch_dicts(AUTO_SYNC_QUERY)
                                  if stock._clean(row["IsActive"]) == "T"],
                    "online_places": [row for row in session._fetch_dicts(ONLINE_PLACE_QUERY) if stock._clean(row["Location"])],
                    "items": session._fetch_dicts(ITEM_QUERY),
                    "cards": session._fetch_dicts(CARD_QUERY),
                    "supplier_stock": session._fetch_dicts(SUPPLIER_STOCK_QUERY),
                    "order_lines": session._fetch_dicts(ORDER_LINE_QUERY),
                    "balances": session.read_balances(),
                }
                guard = stock.check_uom_guard(book["balances"], session.read_multi_uom_item_count())
        except stock.SourceLockTimeout:
            continue
        except stock.CredentialUnavailableError as exc:
            raise RunFailure(stock.FAILURE_CREDENTIAL, "The SQL login password could not be read") from exc
        except stock.SourceReadError as exc:
            raise RunFailure(stock.FAILURE_SOURCE, sanitize_error(str(exc))) from exc
        if guard["result"] != "pass":
            raise RunFailure(stock.FAILURE_UOM, "Stock is kept in more than one unit, so pieces cannot be added up")
        # An empty list of products is not among these: it comes and goes, and judge_source says "cannot know".
        # Nor are the supplier goods: there may be none.
        for name in ("auto_sync", "online_places", "items", "cards"):
            if not book[name]:
                raise RunFailure(FAILURE_EMPTY, "The read of %s gave no rows" % name)
        return book
    raise RunFailure(stock.FAILURE_LOCK_TIMEOUT, "Lock timeout on every attempt")


# ---------------------------------------------------------------------------------------------
# The rules (pure)
# ---------------------------------------------------------------------------------------------


def as_stored(code):
    """A code as AutoCount tells codes apart: without the spaces at its end. One in front belongs to the code."""
    return "" if code is None else str(code).rstrip(" ")


def fold(code):
    """AutoCount's own sorting rule: capitals do not matter, nor do spaces at the end."""
    return as_stored(code).casefold()


class Book:
    """The day's reads, joined by item code."""

    def __init__(self, book):
        self.items = {fold(row["ItemCode"]): row for row in book["items"]}
        self.links = {fold(row["iSKU"]): row for row in book["links"] if stock._clean(row["iSKU"])}
        self.auto_sync = {fold(code) for code in book["auto_sync"]}
        # Off on every unit of the item. An empty field counts as on.
        self.off_card = {fold(row["ItemCode"]) for row in book["cards"]} - {
            fold(row["ItemCode"]) for row in book["cards"] if stock._clean(row["AutoSync"]) != "F"}
        # The one stock rule: only the places that the plugin sends to the shops. Stock elsewhere (wholesale, defective,
        # in transit) never reaches them, so it is no stock here.
        self.online = {fold(row["Location"]): row for row in book["online_places"]}
        self.warehouses = {}  # product: the warehouse ids it is set up in
        for row in book["links"]:
            self.warehouses.setdefault(fold(row["iSKU"]), set()).update(part for part in stock._clean(row["Warehouses"]).split(",") if part)
        # A warehouse that no product at all is set up in is a wrong or a new id: nothing can be said about that place.
        used = set().union(*self.warehouses.values())
        self.warehouse_of = {place: stock._clean(row["WarehouseId"]) for place, row in self.online.items()
                             if stock._clean(row["WarehouseId"]) in used}
        # Whether AutoCount says that any supplier goods stand with us, wherever that is.
        self.has_supplier_goods = any(stock.to_decimal(row["BalQty"]) < 0 for row in book["supplier_stock"])
        own, supplier = Counter(), Counter()  # (item, place): pieces
        for row in book["balances"]:
            own[fold(row["ItemCode"]), fold(row["Location"])] += stock.to_decimal(row["BalQty"])
        for row in book["supplier_stock"]:
            place, balance = fold(row["Location"]), stock.to_decimal(row["BalQty"])
            if balance < 0 and place in self.online and stock._clean(self.online[place]["SupplierGoods"]) == "T":
                supplier[fold(row["ItemCode"]), place] -= balance
        # Our own stock alone: the few supplier goods must not hide a stock table that came back empty.
        self.has_own_stock = any(pieces > 0 and place in self.online for (_, place), pieces in own.items())
        self.places = {}
        for item, place in sorted({*own, *supplier}):
            pieces = own[item, place] + supplier[item, place]
            if pieces > 0 and place in self.online:
                self.places.setdefault(item, []).append({
                    "location": stock._clean(self.online[place]["Location"]), "name": stock._clean(self.online[place]["LocationDescription"]),
                    "pieces": number(pieces), "consigned": number(min(supplier[item, place], pieces))})

    def is_live(self, key):
        item = self.items.get(key)
        return item is not None and stock._clean(item["IsActive"]) == "T" and stock._clean(item["StockControl"]) == "T"

    def is_sent(self, key):
        """The plugin sends its stock: a live item on auto-sync that is not switched off on its card."""
        return self.is_live(key) and key in self.auto_sync and key not in self.off_card

    def lacks(self, key):
        """The places whose warehouse the product is not set up in: SiteGiant refuses its stock there. None: cannot tell, as the
        product is not in the plugin's list today or has no warehouse there at all. The plugin's log of refused sends is not
        asked: it still names items that were added since."""
        mine = self.warehouses.get(key)
        return {place for place, warehouse in self.warehouse_of.items() if warehouse not in mine} if mine else None

    def places_unknown(self):
        """How many items have stock at a place where nobody can tell whether SiteGiant has them."""
        return sum(self.lacks(key) is None or any(fold(place["location"]) not in self.warehouse_of for place in places)
                   for key, places in self.places.items() if key in self.links and self.is_sent(key))

    def open_entries(self, known):
        """{key: entry} of everything that needs somebody: every product in the plugin's list, and those of ``known``
        (in the memory) that are not in it today and have stock for the shops."""
        found = {}
        for key in [*self.links, *(key for key in known if key not in self.links)]:
            linked = key in self.links
            if key not in self.items:
                if linked:
                    row, code = self.links[key], as_stored(self.links[key]["iSKU"])
                    twin = self.items.get(fold(code.lstrip()))
                    found[key] = {"code": code, "part": NO_ITEM, "todo": TODO_IMPORT if code == code.lstrip() else TODO_CODE,
                                  "name": stock._clean(row["ItemName"]), "kit": stock._clean(row["IsKit"]) == "T",
                                  "item_without_space": twin and as_stored(twin["ItemCode"])}
            elif self.is_live(key):
                item = self.items[key]
                places = sorted(self.places.get(key, []), key=lambda place: (-place["pieces"], place["location"]))
                if key in self.auto_sync:
                    lacks = self.is_sent(key) and self.lacks(key) or ()
                    places = [place for place in places if fold(place["location"]) in lacks]
                    part, todo = MISSING_PLACE, TODO_PLACE
                elif key in self.off_card:
                    part, todo = SWITCHED_OFF, TODO_CARD
                else:
                    part, todo = IN_STOCK if places else NO_STOCK, TODO_TICK
                if places or linked and part != MISSING_PLACE:
                    found[key] = {
                        "code": as_stored(item["ItemCode"]), "part": part, "todo": todo,
                        "name": stock._clean(item["Description"]), "size": stock._clean(item["StockSize"]),
                        "colour": stock._clean(item["StockColour"]), "pieces": number(sum(p["pieces"] for p in places)),
                        "consigned": number(sum(p["consigned"] for p in places)), "places": places, "linked": linked,
                    }
        return found

    def still_lacks(self, key, told_places):
        """Of the places that were told for an item, those that SiteGiant still does not have it at, with stock or without."""
        lacks = self.lacks(key)
        return sorted(place for place in told_places if lacks is None or place in lacks) if self.is_sent(key) else []

    def may_come_back(self, key, told_places):
        """Solved only because the plugin's list does not have it today, or because nothing is left at the place where SiteGiant
        does not have it: when it is back, it is no news."""
        if told_places is not None:
            return bool(self.still_lacks(key, told_places))
        return key not in self.links and key not in self.auto_sync and (key not in self.items or self.is_live(key))

    def off_but_listed(self):
        """How many items are off on the item card and still on the plugin's list. Counted only: whether the plugin still
        sends their stock is not known."""
        return sum(self.is_live(key) for key in self.off_card & self.auto_sync & set(self.links))

    def newest_item(self, now):
        """When the newest live stock item was made. A time after the server's own clock is no use."""
        times = [item["CreatedTimeStamp"] for key, item in self.items.items() if self.is_live(key)]
        return max((made for made in times if isinstance(made, datetime) and made <= now), default=None)


    def mark(self, key):
        """What AutoCount says that the item is, by the item import's own rule. The same mark is the same item under another code.
        Empty: AutoCount says too little about it."""
        item = self.items[key]
        return xb_item_rows.mark_of({"Description": item["Description"], "ItemBrand": item["ItemBrand"], "ItemClass": item["ItemClass"],
                                     "Desc2": item["Desc2"], "UDF_StockSize": item["StockSize"], "UDF_StockColour": item["StockColour"],
                                     "UDF_StockGender": item["StockGender"]})

    def named(self, key):
        item = self.items[key]
        return {"code": as_stored(item["ItemCode"]), "name": stock._clean(item["Description"]), "size": stock._clean(item["StockSize"]),
                "colour": stock._clean(item["StockColour"])}


class Orders:
    """The order lines of the last days: for which shop options SiteGiant took another item than the shop's own SKU says."""

    def __init__(self, rows, book, now):
        self.wrong, self.same_item = {}, 0  # {key: entry}; options linked to the same item under another code
        newest, count = {}, Counter()  # only the newest line of an option says how it is linked now; a cancelled one says nothing
        lines, readable = Counter(), Counter()  # shop: lines of the last ORDER_GAP_DAYS days
        self.last_line = None
        for row in rows:
            shop, linked, at = fold(row["ShopSku"]), fold(row["LinkedSku"]), row["OrderedAt"]
            channel = stock._clean(row["Channel"])
            lately = now - at <= timedelta(days=ORDER_GAP_DAYS)
            lines[channel] += lately
            if not shop.strip() or not linked.strip():
                continue
            readable[channel] += lately
            self.last_line = max(self.last_line or at, at)
            if row["Cancelled"]:
                continue
            count[channel, shop, linked] += 1
            if (channel, shop) not in newest or at >= newest[channel, shop][0]:
                newest[channel, shop] = at, linked
        # Shops of which nothing could be read lately; "" stands for all of them.
        self.unread = [""] if not any(readable.values()) else sorted(
            channel for channel in lines if lines[channel] >= ORDER_SAMPLE and not readable[channel])
        for (channel, shop), (at, linked) in newest.items():
            if shop == linked or shop not in book.items or linked not in book.items:
                continue
            if book.mark(shop) and book.mark(shop) == book.mark(linked):
                self.same_item += 1  # a vendor's new code for the same goods is no wrong link
                continue
            self.wrong["|".join((channel, shop, linked))] = {
                "channel": channel, **book.named(shop), "linked": book.named(linked), "last_order_at": minute(at),
                "orders": count[channel, shop, linked], "todo": TODO_LINK}
        self.options = {"|".join(option) for option in newest}

    def corrected(self, key):
        """Whether a newer order shows that the wrong link ``key`` is gone. Without an order of that option nobody knows."""
        return key not in self.wrong and key.rpartition("|")[0] in self.options


def number(value):
    return int(value) if value == int(value) else float(value)


def minute(value):
    return None if value is None else value.strftime(MINUTE)


def judge_source(written, newest, now, linked, days, without_product, without_days, places_unknown, rule):
    """Whether the plugin's own list can be trusted today. ``linked`` products are in it, and ``without_product`` items on
    auto-sync have none there. ``days`` and ``without_days``: {day: the same count} of the days before. The second count
    sees what the first cannot: products that left while as many others came. ``places_unknown``: items with stock at a place where
    nobody can tell whether SiteGiant has them."""
    fell = max(max(days.values(), default=linked) - linked, 0)
    rose = max(without_product - min(without_days.values(), default=without_product), 0)
    reasons = []
    if written is None:
        reasons.append(NO_WRITE_TIME)
    else:
        if newest is not None and written < newest:
            reasons.append(OLDER_THAN_ITEM)
        if now - written > timedelta(days=rule["source_max_age_days"]):
            reasons.append(OLDER_THAN_LIMIT)
    if not linked:
        reasons.append(LIST_EMPTY)
    else:
        if fell >= rule["clear_fall"]:
            reasons.append(LIST_FELL)
        if rose >= rule["clear_fall"]:
            reasons.append(PRODUCTS_MISSING)
        if places_unknown >= rule["clear_fall"]:
            reasons.append(NO_WAREHOUSES)
    state = SOURCE_UNKNOWN if set(reasons) & set(UNKNOWN_REASONS) else SOURCE_OLD if reasons else SOURCE_FRESH
    return {"state": state, "reasons": reasons, "written_at": minute(written), "newest_item_at": minute(newest), "linked": linked, "fell": fell,
            "without_product": without_product, "rose": rose, "places_unknown": places_unknown}


def place_changes(online, known):
    """(gone, new): the plugin's places against the ``known`` ones, {code: name}, of the last email. None yet: no change."""
    today, before = {fold(code): code for code in online}, {fold(code): code for code in known or {}}
    if known is None:
        return [], []
    return ([{"code": before[key], "name": known[before[key]]} for key in sorted(before.keys() - today.keys())],
            [{"code": today[key], "name": online[today[key]]} for key in sorted(today.keys() - before.keys())])


def goods_changes(today, known):
    """What changed in how consignment stock counts since the ``known`` state of the last email. None yet: no change."""
    if known is None:
        return []
    changes = [] if today["some"] == known["some"] else [{"change": GOODS_BACK if today["some"] else GOODS_EMPTY, "code": ""}]
    before = {fold(code): included for code, included in known["places"].items()}
    return changes + [{"change": GOODS_IN if included else GOODS_OUT, "code": code} for code, included in sorted(today["places"].items())
                      if before.get(fold(code), included) != included]


def due(told_on, today, repeat_days):
    return told_on is None or (today - date.fromisoformat(told_on)).days >= repeat_days


def merge(book, state, today):
    """Today's entries with their memory: since when each is open and when each part of it was told.

    On the very first run there is no "since last time": what stands without stock or without an item that day is a
    number, never named as new. Items with stock are always named. When Auto Sync is switched off or on again on the item
    card, or the item comes onto the plugin's list or leaves it, the earlier case is closed and the item starts anew.
    Returns (entries, away): ``away`` are solved only for now (``may_come_back``). They are kept, so that they are no news
    when they come back, and so that stock which arrives in the meantime is told."""
    before = {fold(old["code"]): old for old in [*state["open"], *state["away"]]} if state else {}
    entries = book.open_entries(before)
    for key, entry in entries.items():
        off, missing = entry["part"] == SWITCHED_OFF, entry["part"] == MISSING_PLACE
        old = before.get(key)
        if old is None or (old["off"], old["told_places"] is not None) != (off, missing):
            old = {"first_seen": today.isoformat(), "told": {}, "told_places": []}
        entry.update(first_seen=old["first_seen"], told=dict(old["told"]), off=off,
                     told_places=book.still_lacks(key, old["told_places"]) if missing else None)
        if state is None and entry["part"] in (NO_STOCK, NO_ITEM):
            entry["told"][entry["part"]] = today.isoformat()
    return entries, [old for key, old in before.items() if key not in entries and book.may_come_back(key, old["told_places"])]


def plan_email(entries, orders, source, state, gone, new, goods, today, repeat_days):
    """What today's email has to say; None when there is nothing to tell.

    Named: items with stock that were never told, or not for repeat_days; and what is new since the last email. An item
    that is switched off on its card is named once, when it has stock. More items with stock than fit stay untold, so the
    next day's email names them. An item that SiteGiant does not have at a place is named once for each such place.
    A shop option with a wrong link is named once, however many orders come in that way.
    ``state``: the memory; ``gone`` and ``new``: the places of the shops that changed; ``goods``: how consignment stock counts."""
    rows = sorted(entries.values(), key=lambda e: (-(e.get("pieces") or 0), e["code"]))
    stocked = [e for e in rows if e["part"] == IN_STOCK]
    due_stock = [e for e in stocked if due(e["told"].get(IN_STOCK), today, repeat_days)]
    # An item that was told while it had stock is not new when the last piece is sold.
    new_empty = [e for e in rows if e["part"] == NO_STOCK and not (e["told"].get(NO_STOCK) or e["told"].get(IN_STOCK))]
    new_links = [e for e in rows if e["part"] == NO_ITEM and not e["told"].get(NO_ITEM)]
    new_off = [e for e in rows if e["part"] == SWITCHED_OFF and e["places"] and not e["told"].get(SWITCHED_OFF)]
    new_missing = [e for e in rows if e["part"] == MISSING_PLACE and not {fold(p["location"]) for p in e["places"]} <= set(e["told_places"])]
    ask_refresh = any(due(state["source_told"].get(reason), today, repeat_days) for reason in source["reasons"])
    ask_orders = orders.unread if due(state["source_told"].get(ORDERS_UNREAD), today, repeat_days) else []

    wrong = sorted((pair for pair in orders.wrong.items() if pair[0] not in state["links_told"]), key=lambda pair: (pair[1]["last_order_at"], pair[0]), reverse=True)
    if not (due_stock or new_empty or new_links or new_off or new_missing or gone or new or goods or wrong or ask_refresh or ask_orders):
        return None
    return {"in_stock": due_stock[:MAX_NAMED], "in_stock_waiting": len(due_stock[MAX_NAMED:]),
            "in_stock_told": len(stocked) - len(due_stock), "no_stock": new_empty, "no_item": new_links,
            "switched_off": new_off[:MAX_FEW], "switched_off_waiting": len(new_off[MAX_FEW:]),
            "missing_place": new_missing[:MAX_MISSING], "missing_place_waiting": len(new_missing[MAX_MISSING:]),
            "wrong_link": wrong[:MAX_LINKS], "wrong_link_waiting": len(wrong[MAX_LINKS:]), "orders_unread": orders.unread,
            "gone": gone, "new": new, "goods": goods}


def mark_told(plan, source, online, supplier_goods, state, today):
    """The memory after an email that was sent."""
    state.update(places=online, supplier_goods=supplier_goods)
    for entry in plan[MISSING_PLACE]:
        entry["told_places"] = sorted({*entry["told_places"], *(fold(place["location"]) for place in entry["places"])})
    for part in PARTS:
        for entry in plan[part]:
            entry["told"][part] = today.isoformat()
    state["links_told"].update({key: today.isoformat() for key, _ in plan["wrong_link"]})
    state["source_told"] = {reason: today.isoformat() for reason in [*source["reasons"], *([ORDERS_UNREAD] if plan["orders_unread"] else [])]}


def count_parts(entries):
    counts = Counter(entry["part"] for entry in entries.values())
    pieces = sum(entry["pieces"] for entry in entries.values() if entry["part"] == IN_STOCK)
    return {**{part: counts[part] for part in PARTS}, "pieces": number(pieces)}


# ---------------------------------------------------------------------------------------------
# Files: the memory (this server only), the list and the status (Drive)
# ---------------------------------------------------------------------------------------------


def load_state(path):
    """The memory of the last good run; None when there never was one. A damaged file stops the run: starting
    again from nothing would call every open item old news."""
    try:
        state = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        raise RunFailure(FAILURE_STATE, "The memory file cannot be read") from exc
    try:
        if state["schema"] != STATE_SCHEMA:
            raise ValueError("schema")
        if state["list_of"] is not None:
            date.fromisoformat(state["list_of"])
        for reason, told_on in state["source_told"].items():
            (*SOURCE_REASONS, ORDERS_UNREAD).index(reason)
            date.fromisoformat(told_on)
        # A memory from before this key: its refresh is asked for once more, never once less.
        if state.setdefault("written_at", None) is not None:
            datetime.strptime(state["written_at"], MINUTE)
        for day, linked in state["linked_days"].items():
            date.fromisoformat(day)
            if type(linked) is not int:
                raise ValueError("linked_days")
        # A memory from before these three keys: the counts start today, no place is news, nothing was switched off.
        for day, count in state.setdefault("without_product_days", {}).items():
            date.fromisoformat(day)
            if type(count) is not int:
                raise ValueError("without_product_days")
        if state.setdefault("places", None) is not None and not all(isinstance(name, str) for name in state["places"].values()):
            raise ValueError("places")
        for told_on in state.setdefault("links_told", {}).values():
            date.fromisoformat(told_on)
        # A memory from before this key: how consignment stock counts today is no news.
        goods = state.setdefault("supplier_goods", None)
        if goods is not None and not all(type(value) is bool for value in [goods["some"], *goods["places"].values()]):
            raise ValueError("supplier_goods")
        for entry in [*state["open"], *state["away"]]:
            if type(entry.setdefault("off", False)) is not bool:
                raise ValueError("off")
            told_places = entry.setdefault("told_places", None)  # a list for an item that SiteGiant does not have at a place
            if told_places is not None and not (isinstance(told_places, list) and all(isinstance(place, str) for place in told_places)):
                raise ValueError("told_places")
            if set(entry) != {"code", "first_seen", "told", "off", "told_places"} or not isinstance(entry["code"], str):
                raise ValueError("entry")
            date.fromisoformat(entry["first_seen"])
            for part, told_on in entry["told"].items():
                PARTS.index(part)
                date.fromisoformat(told_on)
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise RunFailure(FAILURE_STATE, "The memory file is damaged") from exc
    return state


def save_state(path, state, entries, run_id):
    state["open"] = [{key: e[key] for key in ("code", "first_seen", "told", "off", "told_places")} for _, e in sorted(entries.items())]
    stock.replace_atomic(path, stock.json_bytes(state), run_id[:8])


def build_list(run_id, read_at, entries, orders, source, book):
    """The result file (runbook, "The list file"). A later job reads this, so its keys are a contract."""
    def rows(*parts):
        chosen = [e for e in entries.values() if e["part"] in parts]
        chosen.sort(key=lambda e: (PARTS.index(e["part"]), -(e.get("pieces") or 0), e["code"]))
        return [{key: value for key, value in e.items() if key not in ("told", "off", "told_places")} for e in chosen]

    return {
        "schema": LIST_SCHEMA, "run_id": run_id, "read_at": read_at.isoformat(timespec="seconds"),
        "list_of": read_at.date().isoformat(),
        # True: complete up to source.written_at; what was linked after that is not known here. False: the plugin's list
        # cannot be trusted today, so an item that is not on this list may still need auto-sync.
        "complete": source["state"] == SOURCE_FRESH,
        "source": {key: source[key] for key in ("state", "reasons", "written_at", "newest_item_at", "fell", "rose")},
        "counts": {**count_parts(entries), "linked": source["linked"], "on_auto_sync": len(book.auto_sync),
                   "without_product": source["without_product"], "switched_off_still_listed": book.off_but_listed(),
                   "places_unknown": source["places_unknown"], "wrong_link": len(orders.wrong), "link_to_same_item": orders.same_item},
        "items": rows(IN_STOCK, NO_STOCK), "without_item": rows(NO_ITEM), "switched_off": rows(SWITCHED_OFF),
        "missing_place": rows(MISSING_PLACE),
        # False: the order lines could not be read, at least not those of the shops in ``unread`` ("": of none of them).
        "orders": {"complete": not orders.unread, "unread": orders.unread, "last_line_at": minute(orders.last_line)},
        "wrong_link": sorted(orders.wrong.values(), key=lambda e: (e["channel"], e["code"])),
    }


# ---------------------------------------------------------------------------------------------
# Email
# ---------------------------------------------------------------------------------------------


def build_event(run_id, today, plan, orders, source, counts):
    """The closed event for n8n: codes, names, pieces and places of items. No customer, price or path."""
    def text(value):
        return value[:MAX_TEXT]

    def label(entry):
        """Name, then the colour and size that it does not say itself as a word of its own."""
        extra = [part for part in (entry["colour"], entry["size"])
                 if part and not re.search(r"(?<!\w)%s(?!\w)" % re.escape(part), entry["name"], re.IGNORECASE)]
        return text(", ".join([entry["name"] or entry["code"]] + extra))

    def with_stock(entry):
        return {"code": text(entry["code"]), "name": label(entry), "pieces": entry["pieces"], "consigned": entry["consigned"],
                "where": text(", ".join("%s %s" % (p["location"], p["pieces"]) for p in entry["places"])), "linked": entry["linked"]}

    def product(entry):
        return {"code": text(entry["code"]), "name": text(entry["name"]), "kit": entry["kit"]}

    to_import = [e for e in plan["no_item"] if e["todo"] == TODO_IMPORT]
    to_correct = [e for e in plan["no_item"] if e["todo"] == TODO_CODE]
    return {
        "schema": EVENT_SCHEMA, "event": EVENT_NAME, "run_id": run_id, "list_of": today.isoformat(), "counts": {**counts, "wrong_link": len(orders.wrong)},
        "source": {key: source[key] for key in ("state", "reasons", "written_at", "linked", "fell", "without_product", "rose", "places_unknown")},
        "in_stock": [with_stock(e) for e in plan["in_stock"]],
        "in_stock_waiting": plan["in_stock_waiting"], "in_stock_told": plan["in_stock_told"],
        "switched_off": [with_stock(e) for e in plan["switched_off"]], "switched_off_waiting": plan["switched_off_waiting"],
        "missing_place": [with_stock(e) for e in plan["missing_place"]], "missing_place_waiting": plan["missing_place_waiting"],
        "wrong_link": [{"channel": text(e["channel"]), "code": text(e["code"]), "name": label(e), "linked_code": text(e["linked"]["code"]),
                        "linked_name": label(e["linked"]), "last_order": e["last_order_at"][:10]} for _, e in plan["wrong_link"]],
        "wrong_link_waiting": plan["wrong_link_waiting"],
        "orders_unread": [text(channel) for channel in plan["orders_unread"][:MAX_SHOPS]],
        "no_stock": [{"code": text(e["code"]), "name": label(e)} for e in plan["no_stock"][:MAX_NAMED]],
        "no_stock_more": len(plan["no_stock"][MAX_NAMED:]),
        "no_item": [product(e) for e in to_import[:MAX_NAMED]], "no_item_more": len(to_import[MAX_NAMED:]),
        "space_code": [{**product(e), "item": e["item_without_space"]} for e in to_correct[:MAX_SPACE]],
        "space_code_more": len(to_correct[MAX_SPACE:]),
        **{name: [{"code": text(p["code"]), "name": text(p["name"])} for p in plan[part][:MAX_PLACES]]
           for name, part in (("places_gone", "gone"), ("places_new", "new"))},
        "places_more": sum(len(plan[part][MAX_PLACES:]) for part in ("gone", "new")),
        "goods": [{**change, "code": text(change["code"])} for change in plan["goods"][:MAX_PLACES]], "goods_more": len(plan["goods"][MAX_PLACES:]),
    }


def send_email(alert, make_event, send, environ=None, transport=None, credential_reader=None):
    """At most one POST. The email code; never the address, the secret or the text. Never raises."""
    try:
        secret = stock.read_alert_secret(alert, environ, credential_reader) if alert["webhook_enabled"] else None
        if alert["webhook_enabled"] and secret is None:
            return EMAIL_NOT_SIGNED  # also on a day without news, so a lost secret shows before it matters
        if make_event is None:
            return EMAIL_NOTHING
        if not send:
            return EMAIL_NO_SEND
        if not alert["webhook_enabled"]:
            return EMAIL_DISABLED
        body = json.dumps(make_event(), ensure_ascii=True).encode("ascii")
        headers = {"Content-Type": "application/json", "User-Agent": USER_AGENT, alert["auth_header_name"]: secret}
        try:
            answer = (transport or stock.post_alert)(alert["webhook_url"], headers, body, alert["timeout_seconds"])
        except (OSError, ValueError, http.client.HTTPException):
            return EMAIL_FAILED
        return EMAIL_SENT if (stock._http_status(answer) or 0) // 100 == 2 else EMAIL_FAILED
    except Exception:  # noqa: BLE001 - a fault in the email must not lose the list.
        return EMAIL_ERROR


# ---------------------------------------------------------------------------------------------
# Run
# ---------------------------------------------------------------------------------------------


def make_list(settings, result, send, source, environ, clock, sleep, transport, credential_reader):
    """One locked run. Fills ``result`` as it goes, so a failure keeps what was already true."""
    shared = settings["stock"]
    archive, delivery = Path(shared["output"]["archive_root"]), Path(shared["output"]["delivery_root"])
    run_id, state_path = result["run_id"], archive / STATE_NAME
    state = load_state(state_path)
    result["list_of"] = state and state["list_of"]
    book_rows = read_book(source or stock.SqlServerSource(shared, credential_reader or stock.read_credential_password),
                          settings, environ, sleep)
    read_at = stock._now(stock.load_zone(shared["timezone"]), clock)
    today, book = read_at.date(), Book(book_rows)
    if not book.has_own_stock:
        raise RunFailure(FAILURE_EMPTY, "No item at all has stock at a place that the shops sell from")
    first_day = (today - timedelta(days=COUNT_DAYS)).isoformat()

    def last_days(name):
        """The counts to compare with. After a gap the newest one there is stands for today, so that it counts for a week more."""
        counts = state[name] if state else {}
        recent = {day: count for day, count in counts.items() if day >= first_day}
        return recent or ({today.isoformat(): counts[max(counts)]} if counts else {})

    days, without_days = last_days("linked_days"), last_days("without_product_days")
    judged = judge_source(book_rows["links_written"], book.newest_item(book_rows["now"]), book_rows["now"], len(book.links), days,
                          len(book.auto_sync - set(book.links)), without_days,
                          book.places_unknown(), settings["rule"])
    online = {stock._clean(row["Location"]): stock._clean(row["LocationDescription"]) for row in book.online.values()}
    known_places = state["places"] if state else None
    gone, new = place_changes(online, known_places)
    supplier_goods = {"some": book.has_supplier_goods,
                      "places": {stock._clean(row["Location"]): stock._clean(row["SupplierGoods"]) == "T" for row in book.online.values()}}
    known_goods = state["supplier_goods"] if state else None
    goods = goods_changes(supplier_goods, known_goods)
    entries, away = merge(book, state, today)
    orders = Orders(book_rows["order_lines"], book, book_rows["now"])
    counts = count_parts(entries)
    result.update(source=judged["state"], counts=counts)

    try:
        stock.publish_verified(delivery / LIST_NAME, stock.json_bytes(build_list(run_id, read_at, entries, orders, judged, book)), run_id[:8])
        result["list_of"] = today.isoformat()
    except OSError:
        result.update(code=FAILURE_DELIVERY, message="The list could not be written to the Drive folder")

    # Written since the last run and old again: that is a new refresh to ask for, not the one that was told.
    old_again = OLD_REASONS if state and state["written_at"] != judged["written_at"] else ()
    source_told = {reason: told_on for reason, told_on in (state["source_told"] if state else {}).items()
                   if reason in (*judged["reasons"], *([ORDERS_UNREAD] if orders.unread else [])) and reason not in old_again}
    memory = {"schema": STATE_SCHEMA, "list_of": result["list_of"], "source_told": source_told,
              "written_at": judged["written_at"], "away": away,
              # The places of the last email, so that a change is told until an email was sent.
              "places": known_places if gone or new else online, "supplier_goods": known_goods if goods else supplier_goods,
              # Kept until a newer order shows the right link: a day without order lines must not make it news again.
              "links_told": {key: told_on for key, told_on in (state["links_told"] if state else {}).items() if not orders.corrected(key)},
              # The best count of each day: a later run of the same day must not forget what the list fell from.
              "linked_days": {**days, today.isoformat(): max(judged["linked"], days.get(today.isoformat(), 0))},
              "without_product_days": {**without_days, today.isoformat(): min(judged["without_product"],
                                                                              without_days.get(today.isoformat(), judged["without_product"]))}}
    try:
        # Before the email: when the memory cannot be written, the same email would go out every day.
        save_state(state_path, memory, entries, run_id)
    except OSError as exc:
        raise RunFailure(stock.FAILURE_WRITE, "The memory file could not be written, so no email was sent") from exc
    plan = plan_email(entries, orders, judged, memory, gone, new, goods, today, settings["rule"]["repeat_days"])
    result["email"] = send_email(shared["alert"], plan and (lambda: build_event(run_id, today, plan, orders, judged, counts)), send,
                                 environ, transport, credential_reader)
    if result["email"] == EMAIL_SENT:
        mark_told(plan, judged, online, supplier_goods, memory, today)
        try:
            save_state(state_path, memory, entries, run_id)
        except OSError as exc:
            raise RunFailure(stock.FAILURE_WRITE, "The email went out, but the memory could not be written: it may come again") from exc


def run(settings, send=True, source=None, environ=None, clock=None, sleep=time.sleep, transport=None, credential_reader=None):
    """One run: read, judge, write the list, email what is due, write the status. Returns the result."""
    shared = settings["stock"]
    zone, run_id = stock.load_zone(shared["timezone"]), uuid.uuid4().hex
    result = {"job": JOB, "run_id": run_id, "code": CODE_OK, "message": None, "list_of": None, "email": EMAIL_RUN_FAILED,
              "source": None, "counts": None, "warnings": []}
    archive, lock = Path(shared["output"]["archive_root"]), None
    try:
        try:
            archive.mkdir(parents=True, exist_ok=True)
            lock = stock.acquire_lock(archive, run_id, stock._now(zone, clock), result["warnings"])
        except OSError as exc:
            raise RunFailure(stock.FAILURE_WRITE, "The work folder cannot be written") from exc
        make_list(settings, result, send, source, environ, clock, sleep, transport, credential_reader)
    except RunFailure as exc:
        result.update(code=exc.failure_class, message=sanitize_error(str(exc)))
    except Exception:  # noqa: BLE001 - recorded as a code, never a traceback with item data.
        result.update(code=stock.FAILURE_INTERNAL, message="Unexpected error")
    result["exit"] = EXIT_OK if result["code"] == CODE_OK else EXIT_FAILED
    try:
        # The run that holds the lock writes the status; a second one must not report over it.
        if result["code"] != stock.FAILURE_ALREADY_RUNNING:
            publish_status(settings, result, stock._now(zone, clock))
    except OSError:
        result.update(exit=EXIT_FAILED, message=result["message"] or "The status file could not be written")
        if result["code"] == CODE_OK:
            result["code"] = FAILURE_DELIVERY
    finally:
        if lock is not None:
            stock.release_lock(lock, run_id)
    return result


def publish_status(settings, result, finished):
    """Codes, days and counts only: the daily health check reads this file (AutoSyncListRules)."""
    counts = result["counts"] or {}
    status = {"schema": STATUS_SCHEMA, "finished_at": finished.isoformat(timespec="seconds"), "code": result["code"], "exit": result["exit"],
              "list_of": result["list_of"], "email": result["email"], "source": result["source"], **{part: counts.get(part) for part in STATUS_PARTS}}
    path = Path(settings["stock"]["output"]["delivery_root"]) / STATUS_NAME
    stock.publish_verified(path, stock.json_bytes(status), result["run_id"][:8])


# ---------------------------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------------------------


def main(argv=None, **hooks):
    parser = argparse.ArgumentParser(description="Daily read-only list of AutoCount items that need auto-sync (#546).")
    sub = parser.add_subparsers(dest="command", required=True)
    check = sub.add_parser("check-settings", help="Check the settings only (reads no data).")
    check.add_argument("--config", required=True)
    once = sub.add_parser("run", help="Make today's list and email what is due.")
    once.add_argument("--config", required=True)
    once.add_argument("--no-send", action="store_true", help="Make the list, never email. Nothing counts as told.")
    args = parser.parse_args(argv)
    try:
        settings = validate_settings(stock.load_settings_file(args.config))
    except ConfigError as exc:
        _print({"code": exc.failure_class, "message": "Settings invalid: %s" % exc})
        return EXIT_FAILED
    if args.command == "check-settings":
        shared = settings["stock"]
        _print({"status": "valid", "auth_mode": shared["identity"]["auth_mode"], "scheduled_logon_type": settings["schedule"]["logon_type"],
                "run_time": settings["schedule"]["run_time"], "alert_enabled": shared["alert"]["webhook_enabled"],
                "rule": settings["rule"], "settings_sha256": settings_sha256(settings), "queries_sha256": queries_sha256()})
        return EXIT_OK
    result = run(settings, send=not args.no_send, **hooks)
    _print(result)
    return result["exit"]


def _print(payload):
    print(json.dumps(payload, indent=2, sort_keys=True, default=str))


if __name__ == "__main__":
    sys.exit(main())
