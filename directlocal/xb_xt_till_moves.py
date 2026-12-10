"""#355 slice S2: the XT till status tool's write parts (AutoCount type and
Shopify customer tag).

Imported by ``xb_xt_till_status.py`` (the owner object and engine). This
module holds what crosses a process or network boundary for slice S2, so each
rule has one home:

* the AutoCount child ``scripts/ac2_xt_till_status_bridge.ps1`` (profile
  ``xt_status_p1``): one read (``xt-member``) and one fenced write
  (``xt-save``) whose payload is checked here before the INTENT row and again
  in the child before any session or claim;
* the Shopify customer read for a create (``XbXtTillCustomer``) and the two
  pinned tag mutations (``tagsAdd`` / ``tagsRemove`` with exactly the one
  configured tag).

The one profile ``xt_status_p1`` allows exactly three writes (G0 addendum r2
section 2), with the traveller type a setting that is never ``MEMBER``,
``GUEST`` or ``Default``:

``on``      ``GUEST`` or ``Default`` -> the traveller type, only if the type and
            ``LastModified`` are still what the parent read (staff win).
``off``     the traveller type -> ``GUEST`` or ``Default``, bound to one open
            period of this tool's ledger, only if the type is still exactly
            the traveller type.
``create``  a new member with the traveller type, the #155 sync's create
            field rules (``sync_p1_payload``), only if neither MemberNo form
            exists.

``MEMBER`` is refused as a source or a target here, in the child and in the
ledger's ``CHECK``s. Only ``MemberType`` is assigned by ``on`` and ``off``;
every other column must read back unchanged.
"""

from __future__ import annotations

import json
import re
import secrets
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

import xb_directlocal as dl
import xb_member_sync as sync
import xb_member_type_move as tm

PROFILE = "xt_status_p1"
BRIDGE_SCRIPT = dl.REPO_ROOT / "scripts" / "ac2_xt_till_status_bridge.ps1"
OPERATIONS = ("xt-member", "xt-save")
MEMBER = "MEMBER"
NON_MEMBER_TYPES = ("GUEST", "Default")
MOVE_KINDS = ("on", "off", "create")
TYPE_NAME_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9_-]{0,19}\Z")
RESERVED_TYPES = ("member", "guest", "default")
PERIOD_ID_RE = re.compile(r"\Axp-[0-9a-f]{32}\Z")
MOVE_ID_RE = re.compile(r"\Axm-[0-9a-f]{32}\Z")
STORED_RE = re.compile(r"\A[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{3}\Z")
SERVER_NOW_RE = re.compile(r"\A[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\Z")
DAY_RE = re.compile(r"\A[0-9]{4}-[0-9]{2}-[0-9]{2}\Z")
SALT_RE = re.compile(r"\A[0-9a-f]{32}\Z")
DIGEST_RE = re.compile(r"\Asha256:[0-9a-f]{64}\Z")
COLUMN_RE = re.compile(r"\A[A-Za-z0-9_]{1,64}\Z")
CUSTOMER_GID_RE = re.compile(r"\Agid://shopify/Customer/[1-9][0-9]{0,19}\Z")
TEXT_MAX = 200

# One payload shape for the three kinds; unused keys are null.
PAYLOAD_KEYS = ("kind", "member_no", "alt_member_no", "from_type", "to_type", "xt_member_type", "expected_last_modified_local", "period_id",
                "name", "mobile_phone", "email_address", "register_date", "salt")
CREATE_FIELDS = ("name", "mobile_phone", "email_address", "register_date")

SKIP_CODES = frozenset({"member_not_found", "type_changed_since_read", "changed_since_read", "type_not_xt_now", "member_no_taken"})
CHILD_CODES = frozenset({"xt_request_invalid", "xt_type_not_allowed", "xt_member_read_failed", "pos_sync_state_unreadable", "member_no_invalid",
                         "member_type_unknown"})
CHILD_ERROR_CODES = dl.BRIDGE_CHILD_ERROR_CODES | CHILD_CODES
REFUSALS_BEFORE_CLAIM = frozenset({"member_type_unknown", "production_book_not_authorised", "xt_type_not_allowed", "xt_request_invalid"})


def type_name_ok(value: Any) -> bool:
    """The traveller type's own rule (a setting): a short AutoCount code,
    never MEMBER, GUEST or Default in any case or with spaces around."""

    return isinstance(value, str) and bool(TYPE_NAME_RE.fullmatch(value)) and value.strip().casefold() not in RESERVED_TYPES


def check_type_name(value: Any, max_length: Any) -> str:
    """The traveller member type (a setting, owner decision D3): a short
    AutoCount code that is not MEMBER, GUEST or Default in any case, and no
    longer than the book's MemberType code column (``max_length``, the
    ``xt_member_type_max_length`` setting). The XT tool's config check and
    the member tools' read of that config (``read_traveller_type``) both use
    this one rule."""

    if isinstance(max_length, bool) or not isinstance(max_length, int) or not 1 <= max_length <= 20:
        raise dl.DirectLocalError("xt_config_xt_member_type_max_length_invalid")
    if not type_name_ok(value):
        raise dl.DirectLocalError("xt_config_xt_member_type_invalid")
    if len(value) > max_length:
        raise dl.DirectLocalError("xt_config_xt_member_type_too_long")
    return value


# The XT tool's config schema has its one home here
# (xb_xt_till_status.CONFIG_SCHEMA is this value), so the member tools can
# recognise that file without importing the XT tool.
CONFIG_SCHEMA = "xb.directlocal.xt_till_status.config.v1"
CONFIG_MAX_BYTES = 65_536


def read_traveller_type(path: Any, prefix: str) -> str:
    """Member tools slice S3 (G0 addendum r2 section 2): the traveller member
    type, read only from the XT tool's own private config. The type lives
    only there; the member core and the tags tool name that file (their
    ``xt_status_config`` setting) instead of holding a copy.

    Only the schema and the two type keys are read; nothing else in that file
    is used or kept. Each failure is one refusal code under ``prefix``:
    ``<prefix>_xt_status_config_unreadable`` (no readable file) or
    ``<prefix>_xt_status_config_invalid`` (not the XT config, or its type
    fails the XT tool's own rule)."""

    if not isinstance(path, str) or not path:
        raise dl.DirectLocalError(f"{prefix}_xt_status_config_invalid")
    try:
        raw = Path(path).read_bytes()
    except OSError:
        raise dl.DirectLocalError(f"{prefix}_xt_status_config_unreadable") from None
    if len(raw) > CONFIG_MAX_BYTES:
        raise dl.DirectLocalError(f"{prefix}_xt_status_config_invalid")
    try:
        value = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError):
        raise dl.DirectLocalError(f"{prefix}_xt_status_config_invalid") from None
    if not isinstance(value, dict) or value.get("schema") != CONFIG_SCHEMA:
        raise dl.DirectLocalError(f"{prefix}_xt_status_config_invalid")
    try:
        return check_type_name(value.get("xt_member_type"), value.get("xt_member_type_max_length"))
    except dl.DirectLocalError:
        raise dl.DirectLocalError(f"{prefix}_xt_status_config_invalid") from None


def _is_member(value: Any) -> bool:
    return isinstance(value, str) and value.strip().casefold() == MEMBER.casefold()


def _text(value: Any, *, required: bool) -> bool:
    if value is None:
        return not required
    return isinstance(value, str) and bool(value.strip()) and len(value) <= TEXT_MAX and not re.search(r"[\x00-\x1f\x7f]", value)


def check_move_payload(payload: Mapping[str, Any], xt_type: str) -> None:
    """Python's copy of the child's write-boundary rules, run before the
    INTENT row. ``xt_type`` is the configured traveller type."""

    if not isinstance(payload, Mapping) or tuple(sorted(payload)) != tuple(sorted(PAYLOAD_KEYS)) or payload["kind"] not in MOVE_KINDS:
        raise dl.DirectLocalError("xt_request_invalid")
    if not type_name_ok(xt_type) or payload["xt_member_type"] != xt_type:
        raise dl.DirectLocalError("xt_type_not_allowed")
    if _is_member(payload["from_type"]) or _is_member(payload["to_type"]):
        raise dl.DirectLocalError("xt_type_not_allowed")
    if not isinstance(payload["member_no"], str) or not dl.MEMBER_NO_RE.fullmatch(payload["member_no"]):
        raise dl.DirectLocalError("xt_request_invalid")
    if not isinstance(payload["salt"], str) or not SALT_RE.fullmatch(payload["salt"]):
        raise dl.DirectLocalError("xt_request_invalid")
    kind = payload["kind"]
    create = {key: payload[key] for key in CREATE_FIELDS}
    if kind == "on":
        if payload["from_type"] not in NON_MEMBER_TYPES or payload["to_type"] != xt_type:
            raise dl.DirectLocalError("xt_type_not_allowed")
        if (not isinstance(payload["expected_last_modified_local"], str) or not STORED_RE.fullmatch(payload["expected_last_modified_local"])
                or payload["period_id"] is not None or payload["alt_member_no"] is not None or any(v is not None for v in create.values())):
            raise dl.DirectLocalError("xt_request_invalid")
    elif kind == "off":
        if payload["from_type"] != xt_type or payload["to_type"] not in NON_MEMBER_TYPES:
            raise dl.DirectLocalError("xt_type_not_allowed")
        if (not isinstance(payload["period_id"], str) or not PERIOD_ID_RE.fullmatch(payload["period_id"])
                or payload["expected_last_modified_local"] is not None or payload["alt_member_no"] is not None or any(v is not None for v in create.values())):
            raise dl.DirectLocalError("xt_request_invalid")
    else:
        if payload["from_type"] is not None or payload["to_type"] != xt_type:
            raise dl.DirectLocalError("xt_type_not_allowed")
        alt = payload["alt_member_no"]
        if alt is not None and (not isinstance(alt, str) or not dl.MEMBER_NO_RE.fullmatch(alt) or alt == payload["member_no"]):
            raise dl.DirectLocalError("xt_request_invalid")
        if payload["expected_last_modified_local"] is not None or payload["period_id"] is not None:
            raise dl.DirectLocalError("xt_request_invalid")
        if not _text(create["name"], required=True) or not _text(create["mobile_phone"], required=False) or not _text(create["email_address"], required=False):
            raise dl.DirectLocalError("xt_request_invalid")
        if not isinstance(create["register_date"], str) or not DAY_RE.fullmatch(create["register_date"]):
            raise dl.DirectLocalError("xt_request_invalid")


def create_fields(*, first_name: Any, last_name: Any, email: Any, digits: str, xt_type: str, today: Callable[[], str]) -> dict[str, Any] | None:
    """The create's member fields by the #155 sync's rules: the name as the
    sync joins it, ``sync_p1_payload`` (RegisterDate = today in Singapore for
    a customer with no sign-up date, ExpiryDate NULL, MobilePhone = the phone
    MemberNo, EmailAddress or NULL), and the sync's text check. None when the
    sync would not store it (no name, or text AutoCount cannot hold)."""

    name = " ".join(part.strip() for part in (first_name, last_name) if isinstance(part, str) and part.strip())
    if not name:
        return None
    customer = sync.ShopifyCustomer(gid="", first_name=first_name, last_name=last_name, phone=None, email=email if isinstance(email, str) and email else None,
                                    created_at=None, updated_at=None, tags=(), registration_at=None, registration_value=None, birthday_value=None)
    payload = sync.sync_p1_payload(customer, name, digits, xt_type, None, today)
    if dl.autocount_text_issue(payload):
        return None
    return {"name": payload["name"], "mobile_phone": payload["mobile_phone"], "email_address": payload["email_address"],
            "register_date": payload["register_date"]}


# --------------------------------------------------------------------------
# The AutoCount child
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class SaveOutcome:
    state: str  # DONE, SKIPPED, NOT_WRITTEN, UNCERTAIN or HELD
    code: str | None
    post_last_modified_local: str | None = None
    type_on_record: bool = False  # the read-back showed the target type (a HELD save still landed)
    changed_fields: tuple[str, ...] = ()


@dataclass(frozen=True)
class MemberRead:
    found: bool
    member_type: str | None = None
    last_modified_local: str | None = None
    fields_digest: str | None = None
    server_now_local: str | None = None

    def __repr__(self) -> str:
        return "MemberRead()"


def failure_code(stdout: bytes, returncode: int | None = None) -> str:
    line, _ = dl._last_output_line(stdout)
    if line is not None:
        try:
            envelope = json.loads(line.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError, RecursionError):
            envelope = None
        if isinstance(envelope, dict) and set(envelope) == {"error"} and envelope["error"] in CHILD_ERROR_CODES:
            return f"bridge_read_failed:{envelope['error']}"
    return dl.bridge_failure_code(stdout, returncode)


def child_refusal(stdout: Any) -> str | None:
    if isinstance(stdout, str):
        stdout = stdout.encode("utf-8", "replace")
    code = failure_code(stdout).removeprefix("bridge_read_failed:") if isinstance(stdout, bytes) else ""
    return code if code in CHILD_ERROR_CODES else None


def classify_save(run: dl.WriteRun, *, claim_exists: bool, kind: str) -> SaveOutcome:
    """Outcome of one ``xt-save`` child. Absence of the claim file is the only
    proof that SaveMember was never reached."""

    if not run.started:
        return SaveOutcome("UNCERTAIN", "claim_without_writer_start") if claim_exists else SaveOutcome("NOT_WRITTEN", "writer_start_failed")
    if run.timed_out:
        if not run.exited:
            return SaveOutcome("UNCERTAIN", "writer_timeout_exit_unconfirmed")
        return SaveOutcome("UNCERTAIN", "writer_timeout") if claim_exists else SaveOutcome("NOT_WRITTEN", "writer_timeout_before_claim")
    if run.exit_code == 3:
        return SaveOutcome("UNCERTAIN", "fence_already_claimed")
    if run.exit_code != 0:
        if claim_exists:
            return SaveOutcome("UNCERTAIN", "writer_failed_after_claim")
        refusal = child_refusal(run.stdout)
        return SaveOutcome("NOT_WRITTEN", refusal if refusal in REFUSALS_BEFORE_CLAIM else "writer_failed_before_claim")
    try:
        outcome = json.loads(run.stdout.strip().splitlines()[-1])
    except (json.JSONDecodeError, IndexError, RecursionError, AttributeError):
        outcome = None
    if not isinstance(outcome, dict):
        return SaveOutcome("UNCERTAIN", "writer_outcome_invalid")
    if outcome.get("status") == "skipped":
        if set(outcome) == {"status", "code"} and outcome["code"] in SKIP_CODES and not claim_exists:
            return SaveOutcome("SKIPPED", outcome["code"])
        return SaveOutcome("UNCERTAIN", "writer_outcome_invalid")
    changed = outcome.get("changed_fields")
    changed = [] if changed is None and kind == "create" else ([changed] if isinstance(changed, str) else changed)
    post = outcome.get("post_last_modified_local")
    valid = (
        outcome.get("status") == "saved" and outcome.get("save_invocation_count") == 1 and claim_exists
        and all(isinstance(outcome.get(k), bool) for k in ("readback_found", "readback_type_match", "fields_unchanged", "outbound_queue_changed"))
        and isinstance(changed, list) and all(isinstance(c, str) and COLUMN_RE.fullmatch(c) for c in changed)
        and (post is None or (isinstance(post, str) and STORED_RE.fullmatch(post)))
    )
    if not valid:
        return SaveOutcome("UNCERTAIN", "writer_outcome_invalid")
    fields = tuple(sorted(changed))[:20]
    if not outcome["readback_found"]:
        return SaveOutcome("UNCERTAIN", "readback_absent")
    if not outcome["readback_type_match"]:
        return SaveOutcome("HELD", "readback_type_mismatch", post, False, fields)
    if not outcome["fields_unchanged"]:
        return SaveOutcome("HELD", "readback_fields_changed", post, True, fields)
    if outcome["outbound_queue_changed"]:
        return SaveOutcome("HELD", "outbound_queue_changed", post, True, fields)
    if post is None:
        return SaveOutcome("HELD", "readback_last_modified_missing", None, True, fields)
    return SaveOutcome("DONE", None, post, True, fields)


class XtBridgeClient(tm.TypeMoveBridgeClient):
    """``ac2_xt_till_status_bridge.ps1``: one read and one fenced save. The
    process start and the fenced write runner are the type move's."""

    def __repr__(self) -> str:
        return "XtBridgeClient()"

    def _read(self, operation: str, value: Mapping[str, Any]) -> Mapping[str, Any]:
        try:
            process = self._start(["-Operation", operation, "-EnableProductionAdapter"])
        except OSError:
            raise dl.BridgeError("bridge_start_failed") from None
        try:
            stdout, _ = process.communicate(self._stdin(value), timeout=self.read_timeout_seconds)
        except dl.subprocess.TimeoutExpired:
            process.kill()
            process.communicate()
            raise dl.BridgeError("bridge_read_timeout") from None
        if process.returncode != 0:
            raise dl.BridgeError(failure_code(stdout, process.returncode))
        line, _ = dl._last_output_line(stdout)
        try:
            result = json.loads(line.decode("utf-8")) if line is not None else None
        except (UnicodeDecodeError, json.JSONDecodeError, RecursionError):
            raise dl.BridgeError("bridge_output_invalid") from None
        if not isinstance(result, dict):
            raise dl.BridgeError("bridge_output_invalid")
        return result

    def scan(self, *args: Any, **kwargs: Any) -> Any:  # not offered by this entry point
        raise dl.DirectLocalError("xt_operation_not_offered")

    def counts(self) -> dict[str, Any]:  # not offered by this entry point
        raise dl.DirectLocalError("xt_operation_not_offered")

    def member(self, member_no: str, salt: str) -> MemberRead:
        result = self._read("xt-member", {"member_no": member_no, "salt": salt})
        return parse_member_read(result)

    def save(self, payload: Mapping[str, Any], *, move_id: str, xt_type: str, deadline: datetime,
             on_started: Callable[[int, str | None], None] = lambda pid, created: None) -> SaveOutcome:
        check_move_payload(payload, xt_type)
        if not MOVE_ID_RE.fullmatch(move_id):
            raise dl.DirectLocalError("xt_request_invalid")
        fence_id = "fence-" + move_id[3:]
        salt = secrets.token_hex(16)
        text = dl.canonical_payload(payload)
        stdin = {"fence_id": fence_id, "payload_canonical": text, "payload_digest": dl.payload_digest(salt, text), "digest_salt": salt}
        arguments = ["-Operation", "xt-save", "-EnableProductionAdapter", "-FenceId", fence_id,
                     "-ClaimDirectory", str(self.claims), "-WriteDeadlineUtc", deadline.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")]
        wait = (deadline - dl.utc_now()).total_seconds() + dl.WRITER_GRACE_SECONDS
        run = self._write(arguments, stdin, wait_seconds=wait, on_started=on_started)
        return classify_save(run, claim_exists=(self.claims / f"{fence_id}.claim").exists(), kind=str(payload["kind"]))


def parse_member_read(result: Mapping[str, Any]) -> MemberRead:
    server = result.get("server_now_local")
    if not isinstance(result.get("found"), bool) or not isinstance(server, str) or not SERVER_NOW_RE.fullmatch(server):
        raise dl.BridgeError("bridge_output_invalid")
    if not result["found"]:
        return MemberRead(False, server_now_local=server)
    if not (isinstance(result.get("member_type"), str) and isinstance(result.get("fields_digest"), str) and DIGEST_RE.fullmatch(result["fields_digest"])):
        raise dl.BridgeError("bridge_output_invalid")
    modified = result.get("last_modified_local")
    return MemberRead(True, member_type=result["member_type"], fields_digest=result["fields_digest"], server_now_local=server,
                      last_modified_local=modified if isinstance(modified, str) and STORED_RE.fullmatch(modified) else None)


# --------------------------------------------------------------------------
# Shopify: the customer read for a create and the two tag mutations
# --------------------------------------------------------------------------

CUSTOMER_QUERY = """query XbXtTillCustomer($id: ID!) {
  customer(id: $id) { id firstName lastName email defaultPhoneNumber { phoneNumber } }
}"""
TAGS_ADD_MUTATION = """mutation XbXtTillTagAdd($id: ID!, $tags: [String!]!) {
  tagsAdd(id: $id, tags: $tags) { node { ... on Customer { id tags } } userErrors { field message } }
}"""
TAGS_REMOVE_MUTATION = """mutation XbXtTillTagRemove($id: ID!, $tags: [String!]!) {
  tagsRemove(id: $id, tags: $tags) { node { ... on Customer { id tags } } userErrors { field message } }
}"""
TAG_MUTATIONS = {"add": (TAGS_ADD_MUTATION, "tagsAdd"), "remove": (TAGS_REMOVE_MUTATION, "tagsRemove")}
TAG_MUTATION_TEXTS = frozenset(text for text, _field in TAG_MUTATIONS.values())


@dataclass(frozen=True)
class Customer:
    gid: str
    first_name: str | None
    last_name: str | None
    email: str | None
    phone: str | None

    def __repr__(self) -> str:  # holds personal data
        return "Customer()"


def parse_customer(data: Any, gid: str) -> Customer | None:
    """The ``customer`` field; None when Shopify has no such customer."""

    if not isinstance(data, dict) or set(data) != {"customer"}:
        raise dl.DirectLocalError("shopify_response_shape_invalid")
    node = data["customer"]
    if node is None:
        return None
    if not isinstance(node, dict) or node.get("id") != gid:
        raise dl.DirectLocalError("shopify_response_shape_invalid")
    values = {}
    for key in ("firstName", "lastName", "email"):
        value = node.get(key)
        if value is not None and not isinstance(value, str):
            raise dl.DirectLocalError("shopify_response_shape_invalid")
        values[key] = value
    number = node.get("defaultPhoneNumber")
    if number is not None and (not isinstance(number, dict) or (number.get("phoneNumber") is not None and not isinstance(number.get("phoneNumber"), str))):
        raise dl.DirectLocalError("shopify_response_shape_invalid")
    return Customer(gid, values["firstName"], values["lastName"], values["email"], number.get("phoneNumber") if number else None)


def check_tag_write(op: Any, gid: Any, tag: Any, configured_tag: str) -> None:
    """The one place a tag mutation's variables are checked, before any
    INTENT row: a customer ID and exactly the configured tag."""

    if op not in TAG_MUTATIONS:
        raise dl.DirectLocalError("xt_tag_operation_not_offered")
    if not isinstance(gid, str) or not CUSTOMER_GID_RE.fullmatch(gid):
        raise dl.DirectLocalError("xt_tag_customer_invalid")
    if not isinstance(tag, str) or tag != configured_tag:
        raise dl.DirectLocalError("xt_tag_not_allowed")
