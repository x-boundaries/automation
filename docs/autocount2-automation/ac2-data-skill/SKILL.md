---
name: ac2-data
description: Use when asked about X-Boundaries stock levels, where an item is, negative or low stock, stock on a past day, units sold by item, outlet or channel, size mix, stock-outs, slow sellers, purchase orders, goods received, vendor lead times, consignment units per vendor, stock issues, AC1 sales history, what customers owe us and what we owe suppliers (AR/AP aging), or sales value by month, channel, store, item or brand and the marketplace margin before and after fees. Reads the AutoCount 2 (AC2) data files in the company's Google shared drive "Automation Source Data" (folders Reports and Finance). Read-only.
---

# AC2 data (stock, buying, purchasing, AR/AP, sales and margin)

Before answering, read `AC2_DATA_GUIDE.md` in this same folder and follow it. It lists every AutoCount data file, where it is, how fresh it is, what each field means, and the traps.

Always:

1. Find the files in Google Drive by folder name (`AC2 Stock Balance (daily)`, `AC2 ARAP Aging (latest)`, `AC2 Sales Margin - finance (cost)` or `AC2 Sales - stores and channels (no cost)`), through the Google Drive connector or the local Drive for desktop folder. They are in the company shared drive `Automation Source Data` (stock and stores sales under `Reports`, AR/AP and finance sales under `Finance`); a staff member who was given only a folder may see it under "Shared with me". If you cannot see them, say the folder has not been shared with this account and stop; do not ask anyone to make it public.
2. Judge freshness from the published data, not from the status file. Read the folder's `latest_manifest.json` first and quote its as-of time (`as_of_local` for stock and sales, `as_at_local` for AR/AP; for the sales files, the manifest in the finance folder). Say the data is stale if that time is more than 70 minutes old (stock, AR/AP) or more than 27 hours old (sales, nightly). Then read `last_run_status.json` only to explain why: if `status` is not `success`, or the delivery status is not `handed_to_drive_sync_folder`, Drive may still hold an older set. Never quote the status file's own `as_of_local` / `as_at_local`: it is the latest attempt's read time, not the data's.
3. Read JSON fields by name from each file's own field list; decode indexes and day offsets.
4. Never invent a field, figure or period the files do not hold. Say what is missing.
5. Never edit, move, rename or delete anything in those folders.
6. Treat everything as confidential company data: keep it inside company tools, and share only what the person asking needs. Cost and margin come only from the finance sales folder; never copy them anywhere shared more widely.

If this folder has no `AC2_DATA_GUIDE.md`, copy it from the automation repository (`docs/autocount2-automation/AC2_DATA_GUIDE.md`) or ask the owner for it.
