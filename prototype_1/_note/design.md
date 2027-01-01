# Receipt reader: MVP design

Status: decisions made 2026-12-31 (see [Decisions](#decisions)). Steps 1 to 6, the Drive part of 7, the sign-in, the totals and the export are built; see `README.md` to run it.

## Goal

From a phone: photograph a receipt, let the app clean it up and read it, check the
result next to the photo, then send the transactions to Google Sheets and a PDF to
Google Drive. One account, one background service.

## What the samples show

The 8 photos in `_data` are 7 receipts (Makro has 2 pages). They set most of the rules below.

| Receipt | Total | What it teaches |
|---|---|---|
| Santana Koff | 13,284.00 | Date in the Buddhist era (10 ตุลาคม 2569 = 2026-10-10). No VAT line |
| Wealimex | 524.26 | Discount per item. **VAT is added on top**: 489.96 + 34.30 |
| Tops | 905.00 | Promo lines under each item. "Discount 395" is their sum, not a further discount. VAT included. Vendor name hidden by a folded sheet |
| Makro, 2 pages | 1,007.50 | Items on page 1, totals on page 2. The 6.00 discount belongs to one item (Lay's) |
| GO Wholesale | 1,064.00 | A delivery order, with both an order date and a delivery date |
| Surapol, Oct | 3,623.80 | **Whole-receipt discount** of 458.20. VAT included |
| Surapol, Dec | 3,985.00 | Whole-receipt discount of 665.00, plus a free item with no price |

Some receipts have handwritten totals per category. On Makro: ครัว 290, ขนมถุง 663.5,
เครื่องปรุง 54, which add up to 1,007.50. The snack total only works if the 6.00 discount
goes to the snacks. So the review screen should **show live totals per category**: that is the
sum you now do by hand.

## User flow

1. **Add**: take photos or pick from the gallery; add, reorder or remove pages.
2. **Check pages**: the app shows each page with its detected outline. Good pages need no
   action; doubtful ones are marked, and open a corner / rotate editor.
3. **Read**: one tap sends all pages of the receipt in one AI request.
4. **Review**: photo beside the fields. Fix values, choose categories, settle discount and VAT.
5. **Confirm**, and attach proof of payment (now or later).
6. **Send** to Google Sheets and / or Google Drive, as two separate buttons.

## Screens (mobile first, about 390 px wide)

| Screen | Content |
|---|---|
| Receipts (home) | Total expense of the period in big text, per month; period and vendor; export; search; status; sort by vendor; badges for Sheet / Drive; large "+ Add" button |
| Pages | Page thumbnails, outline status, corner and rotate editor, "Read receipt" |
| Review | Zoomable photo on top (collapsible), fields and item cards below, sticky footer with total and check result |
| Receipt detail | Confirmed data, proof of payment, send buttons, edit, delete |
| Categories | Add, rename, reorder, deactivate; optional hint for the AI ("mayonnaise, eggs -> ครัว") |
| Settings | Google connection, target Sheet and Drive folder, vendors |

Controls are at least 44 px high with 16 px text (smaller inputs make iPhones zoom in).
The old app's 13 px desktop stylesheet is therefore not reused.

## Stack

Same as `_auto_por_tho`: FastAPI, Jinja, HTMX, small plain JS modules, SQLite with SQLAlchemy
and Alembic, OpenCV, PyMuPDF, pytest. No build step. Google is called over plain HTTP (`httpx`), without its client libraries.

One process holds the web server and two job threads: one for AI calls, one for the rest.

### Reuse from the old app

| Old file | Use here |
|---|---|
| `app/jobs.py`, `app/db.py`, `app/config.py` | Copy; jobs point to a receipt instead of an assignment |
| `app/pipeline/s02.py`: read, rotate, warp, corner order | Copy |
| `app/pipeline/s02.py`: `detect_paper` | Rework (see below) |
| `app/pipeline/s02.py`: `output_size` | Replace: it forces A4, and receipts come in many shapes |
| `app/static/corners.js` | Copy; larger touch handles and a magnifier |
| `app/services/s07.py`: API client, retries, cut-off handling, usage and cost | Copy, minus the grading parts |
| `app/pipeline/s07.py`: `parse_json`, `prepare`, `input_hash` | Copy |
| Login, courses, page matching, ink snapping | Not used |

Code is copied into `prototype_1`, not imported, so the old app stays untouched.

## Photo preprocessing

Order: original -> EXIF rotation -> find paper -> straighten and crop -> scale down.
The original is always kept. Edits are stored as instructions (4 corners + quarter turns), so any
fix can be redone or undone.

**How the paper is found** (`app/pipeline/photo.py`): look for the largest *bright and colourless*
area, and for the largest area *unlike the background* along the photo's edges (this handles shadows
and warm light), at several thresholds; then take the 4-sided shape around it that adds the least area. Nothing on
the paper is cut off, and a folded corner is completed. The old `detect_paper` failed on 2 of the 8
samples (it took the grey laptop lid for paper).

Result on the samples: 7 of 8 are right without help, including Makro page 2 with its folded corner.
Tops, which lies under a folded-over sheet, is marked "Check outline" and needs its corners dragged.

- A page is marked when the paper reaches the photo's edge, is small, or has an uneven outline.
- If no paper is found, the whole photo is used. A bad outline never blocks reading.
- White paper on a white table has not been tried; expect to set corners by hand there.

Output keeps the paper's own proportions. It is not made square, since that would distort or
shrink the text. The long side is about 2000 px, as in the old app. Sideways pages are fixed
with a rotate button.

## AI reading

Same engine: OpenAI-compatible client to OpenRouter, default `qwen/qwen3.8-flash`, model set in
`.env`. One request per receipt with all pages, the category list and a fixed JSON format.

Returned:

- vendor, tax ID, document number, document type;
- date as printed and as ISO (the order date on a delivery order);
- items: description, product code, quantity, unit price, amount, item discount, category,
  confidence for the reading and for the category, page;
- receipt level: subtotal, discount, VAT amount, VAT mode (`included` / `added` / `none`), total;
- handwritten notes and reference numbers (such as `191051-3`), saved in the receipt's note.

Prompt rules from the samples: day comes before month; years above 2400 are Buddhist era; a
promo line belongs to the item above it; a discount total that repeats the item discounts is
not counted again; unreadable values are `null`, never guessed; unknown category is `null`.

**Tried on the samples (2026-12-31).** Without reasoning, a reading takes 6-12 s and costs about $0.001;
with low reasoning 10-117 s, with equally good numbers. So the app reads without reasoning first, and once
more with it when the result does not add up. With low reasoning, date, total and sum were right on all 7;
without, one sum was wrong in one run. Weak point in every setting: spelling of Thai names, including
vendors, with high stated confidence (สุรพล ไฟน์เนสท์ became "Sara Fun"). The tax ID was read correctly, so
the app remembers vendor names by tax ID (next section). Requests go only to providers that do not collect the data.

**Known vendors and items.** The app looks up what the user has confirmed before; the AI only fills in the rest.
- *Learning*: only when a receipt is confirmed, never from the AI's guesses. The latest confirmation wins, for future
  receipts only. The confirmed name replaces the printed one. One name per tax ID, one category per item.
- *Vendor*: by tax ID (check digit verified); without a usable one, by exactly a name used before. A similar name, or a
  tax ID with one digit different, is only suggested ("Is it ...?"). The check digit does not cover the third digit.
- *Item*, within one vendor: same product code, or exactly a name read before -> "Known". A similar name -> category
  filled in, but marked "Like a known item". Otherwise the AI decides, with the latest 100 confirmed items as examples.
- The user's own tax IDs are stored on the page Known and never taken for a vendor's.
- A deleted confirmed receipt leaves its number, vendor, document number and photo hashes, so that adding it again is noticed.

**Checks by the app.** A model's own confidence is not reliable enough alone, so the app also tests:

- quantity x unit price - item discount = amount;
- items - receipt discount + VAT (only if `added`) = total;
- date is valid, not in the future and not unusually old;
- vendor + document number, or the same photo, already exists (duplicate warning).

Failed checks and low confidence are highlighted. A mismatch can be confirmed, but only
after an explicit "save anyway".

## Expenses without a normal receipt

**1. Only a payment slip** (built). *Payment slip only* on the first page; each picture is an expense of its own.

- Slips are not cropped and are read at once, with their own instructions. Date, amount and reference come from the slip; the
  vendor is the recipient (the shop in brackets for ถุงเงิน); the item is the note typed in the bank app, if there is one.
- A slip never gives a tax ID: the biller ID contains a number that passes as one, and all ถุงเงิน shops would become one vendor.
- A transfer fee goes in the note, not in the total.
- Such an expense is a receipt that has proofs of payment but no pages. If the receipt turns up, add its photo there and read again.
- Warnings before confirming: the same slip or reference number was added before; a receipt and a slip-only expense with the
  same amount are at most 3 days apart. Two slips with the same amount are normal and give no warning.

**2. Online orders** (built): Shopee, Lazada, TikTok Shop, Grab and others. *Online order* on the first page; all screenshots
chosen together are one order, and are read at once.

- The vendor is the platform, the shop's name is in the note, so that there is one total and one folder per platform, and items
  are remembered across its shops. Without a platform (a shop's own website) the vendor is the shop.
- Order date and order number. The order total counts, not the item prices: the difference is a discount (vouchers, coins,
  shipping together). Crossed-out prices are ignored. An item visible in two overlapping screenshots counts once.
- Shipping and fees larger than the vouchers become an item of their own. If the items do not explain the total, the app says so.
- Prices in another currency are never taken as baht: the amounts stay empty, and the original total is in the note.
- The choice is stored (`receipt.read_as`). *Read as a normal receipt* / *Read as an online order* corrects a wrong button.
- Safety net: a phone screenshot added as a receipt (tall, with rows of one single colour) is not straightened, and the AI is
  asked whether it is an order. Paper receipts are never asked: with those instructions, Makro failed to add up in 2 of 6
  readings, without them in 0 of 5.

**3. Cash, no document** (built). *Enter by hand* on the first page opens the review form with today's date and one empty item.

- Needed: who was paid, date, and for each item name, amount and category. The total is the sum of the items.
- The PDF is a page made by the app with these details, which says that there is no receipt. It comes with its own Thai font
  (Sarabun, `app/fonts`), because a server may have none. It is not the form ใบรับรองแทนใบเสร็จรับเงิน, and has no place to sign.
- A slip or a receipt can be added later. Warning before confirming: another expense with a document has the same name and
  amount, at most 3 days apart.

The sheet and the CSV have a column **Evidence**: `receipt`, `slip` or `none`. It is added to the right of the existing columns.
Rows sent before stay empty there until they are sent again; they do not count as changed.

## Discount and VAT

Item discounts are already part of the item's net amount. For a **receipt discount** the app asks:

1. **Apply to chosen items** (one or several, split by amount);
2. **Spread over all items** by amount;
3. **Keep as a separate transaction** (negative amount, own category).

VAT depends on the mode:

- `included`: information only, no transaction, otherwise it would be counted twice;
- `added`: the same three choices, with "spread over all items" preselected.

Money is stored as whole satang. Rounding differences go to the largest item, so the
transactions always add up to the receipt total.

## Data model

| Table | Main fields |
|---|---|
| `category` | name, hint, position, active |
| `vendor` | display name, tax ID, other names seen |
| `receipt` | ref, vendor, date, document no., subtotal, discount, VAT, VAT mode, total, status, note |
| `page` | receipt, kind (`receipt` / `proof`), order, original file, hash, rotation, corners, check flag |
| `line` | receipt, ref, kind (`item` / `discount` / `vat`), description, qty, unit price, amount, item discount, allocated discount, allocated VAT, net, category, confidences |
| `ai_call` | receipt, model, prompt version, input hash, raw reply, tokens, cost, error |
| `export` | receipt, target (`sheet` / `drive`), remote ID, content hash, sent at, error |
| `deleted_receipt` | ref, vendor, date, document no., photo hashes, sent to, deleted at |
| `job` | as in the old app |

- Receipt status: `draft -> reading -> review -> confirmed`. A failed reading returns to `draft` with the error.
- Sent state is separate, per target. If the receipt changed after sending, it shows "changed since sent".
- `vendor` is matched by tax ID first, then by name, so "Makro" and "บริษัท ซีพี แอ็กซ์ตร้า" share one Drive folder.
- Used categories are deactivated, not deleted. Reading again never overwrites your edits without asking.

Files live in `data/receipts/<id>/` as `original/`, `photo/`, `page/` and `pdf/`. The PDF is made when it is opened or sent, and made again when anything in it changed.

## Google Sheets

The app writes to **your existing spreadsheet**, in a tab called `transaction`, one row per item
(plus separate discount / VAT rows). If the tab is missing it is created; if it exists, rows are
added below what is there. Other tabs are never touched. Columns, found by their heading in row 1:

`Line ID | Receipt ID | Date | Vendor | Document no. | Description | Qty | Net amount | Category | Type | PDF link | Sent at | Evidence`

Missing headings are added to the right of the existing ones, so your own columns stay where they are.

IDs never change and are never reused, for example `R-000123` and `R-000123-02`. On each send:

- ID already in the sheet: that row is **updated**, so edits made in the app (amount, category, ...) show up;
- ID not in the sheet: a row is added at the bottom;
- item removed from the receipt in the app: its row **stays, with Net amount set to 0**.

The first send of a receipt refuses if its ID is already in the sheet: those rows come from another installation, or from
before the database was lost, and would otherwise be overwritten.

**The app never deletes a row.** The lookup uses the sheet itself, not a remembered row number, so
sending twice, sorting the sheet, or a crash halfway creates no duplicates. Manual edits in the
app's columns are overwritten on resend; other columns are left alone.

## Deleting

- Receipts and their files stay on the laptop after sending, until you press **Delete**.
- **Delete** removes the receipt, its photos and its PDF from the app (the laptop) only, after a confirmation. It cannot be undone.
- **The app has no function to delete from Google.** The PDF in Drive and the rows in the sheet stay; remove them in Google yourself if needed.
- The app keeps a small record of a deleted receipt (ID, vendor, document number, photo hash, whether it was sent). IDs are never reused, and adding the same receipt again gives a warning, since sending it would create a second entry.

## Google Drive

`<root>/<Vendor>/<YYYY-MM>/2026-10-16_Makro_409901063249_R-000123.pdf`

- The PDF contains the processed receipt pages, then the proof of payment. The month is the receipt's date, not the upload date.
- Photos become A4 pages; a PDF proof is taken over as it is (at most 20 pages, no password).
- Proof can be an image or a PDF. Images such as bank slips are not cropped unless you ask.
- Proof can be added, changed or removed while the receipt is confirmed. One slip may be used for several receipts.
- Resending replaces the same file and moves it if the vendor or date changed. The file's Drive ID is reserved and stored before the upload, so a crash or a lost connection does not create a second copy.
- `<root>` is "Receipt reader". Folders are remembered by ID, so they can be renamed or moved in Drive. A file or folder in the bin is made again.
- After the first upload the link is written to the sheet by itself, if the receipt's rows there are up to date. Otherwise it goes along with the next send.
- Proof added after sending marks the PDF "changed since sent".

## Google access

Sign in once with **your own Google account** (OAuth). A service account is a poor fit: it has
no storage of its own for files in a normal My Drive.

- The app asks only for `drive.file`: it sees only files it created or that you picked for it. It creates its own root folder in Drive; you can move or rename it.
- **Sign-in and choosing the spreadsheet are one step** (Google's picker for desktop apps). Google sends the browser back to `127.0.0.1`, so this is done once on the PC, not the phone.
- If this does not work out, the fallback is the broader `spreadsheets` permission, which covers all your spreadsheets.
- The Google Cloud project is of the type "Personal": only the owner signs in, no review. ("Testing" would expire after 7 days.)
- The token stays in the data folder, never in git.

### Setting up the Google personal app

Done once, in a browser. It gives the client ID and client secret that the app needs.

Before you start:

- Use the Google account that owns the spreadsheet and the Drive. **Only the account that creates the personal app can ever
  sign in to it**, not even another owner of the project. With several accounts in the browser, check the picture at the top right.
- The type can't be changed later, in either direction. An existing project of the type External or Internal can't be used.

**1. Create the project and the client**

1. Open <https://console.cloud.google.com/auth/overview/personal>.
2. Create a new project, or take the one it suggests (`personal-mode-app`).
3. Application type: **Desktop app**. Leave the option for an AI-powered agent off.
4. Accept the terms and press **Continue**.
5. Copy the **client ID** and the **client secret** now, or press **Download JSON**. The full secret is never shown again.
   Keep it out of git.

**2. Enable three APIs**

Open each link, check that the new project is selected at the top, and press **Enable**:

- [Google Picker API](https://console.cloud.google.com/apis/library/picker.googleapis.com), to choose the spreadsheet
- [Google Sheets API](https://console.cloud.google.com/apis/library/sheets.googleapis.com), to write the rows
- [Google Drive API](https://console.cloud.google.com/apis/library/drive.googleapis.com), to upload the PDFs

**3. Put the values in `.env`** and restart the app:

```
APP_GOOGLE_CLIENT_ID=...
APP_GOOGLE_CLIENT_SECRET=...
```

**4. Connect**

1. Open <http://127.0.0.1:8010/settings> on the PC where the app runs. If it runs on the server, open the SSH tunnel first:
   [deployment.md, step 9](deployment.md#9-connect-google).
2. Press **Connect and choose spreadsheet**, sign in with the same Google account, and pick the file. It must be a Google
   Sheet; an Excel file stored in Drive is not listed.
3. Press **Write test row** twice. The second time it must say that the same row was updated.

**If something goes wrong**

| What you see | What to do |
|---|---|
| `client_user_mismatch` | Signed in with another Google account. Use the one that created the personal app |
| "Google is not set up yet" | The ID or secret is missing in `.env`, or the app was not restarted |
| An error that an API "has not been used" or "is disabled" | Enable it (part 2) in the right project, and wait a few minutes |
| The client secret is lost | In the console, under Google Auth Platform > Clients, open the client and press **Add secret**. Put the new one in `.env`, restart, then disable and delete the old one |
| "The Google sign-in has expired or was withdrawn" | Connect again (part 4) |

Google's own pages: [personal mode](https://support.google.com/cloud/answer/15544987),
[user types](https://support.google.com/cloud/answer/15549945), [clients and secrets](https://support.google.com/cloud/answer/15549257).

## Running it and privacy

- The old app accepts connections only from its own PC. This one must be reachable from the phone, so it has a sign-in (see below).
- It runs on your Windows PC and listens only on `127.0.0.1`. A **Cloudflare Tunnel** makes it reachable from the phone over HTTPS.
- The tunnel address is on the public internet, so every page except the sign-in page needs a signed-in browser. Cloudflare Access can stand in front of it as a second protection.
- The app needs its own tunnel: containers with the same token share the requests between them.
- The app also refuses unknown host names and form posts coming from other websites.
- Camera capture uses the phone's normal photo picker, so HTTPS is not required.
- Later it runs on a Linux server, as one supervisor program (`deploy/`), behind nginx on another server. The two talk over WireGuard: the app listens on its VPN address (`APP_HOST`) and believes only the nginx server about the visitor's address (`FORWARDED_ALLOW_IPS`). Google is then connected through an SSH tunnel.
- Receipts show names, addresses, phone numbers and tax IDs, and the photos go to OpenRouter and the model's provider. Check their data policy.
- The sample photos in `_data/` are already in the first commit ("Init"). There is no remote yet, so they are only on this PC. Remove them from the history before pushing anywhere, and add `_data/`, `.env` and the data folder to `.gitignore`.

## Sign-in

- One account (table `account`), no roles yet. It is created on the command line (`python -m app.account`), not on a web page: behind nginx a stranger can look like the owner.
- The check stands before all pages, so a new page is closed unless it is added to the open ones.
- The cookie holds a random token, the database its hash (table `login`), for 30 days. Signing out or changing the password makes it worthless at once.
- The password is stored as an scrypt hash. Five wrong ones from one address in 15 minutes, or 50 from all together, and signing in has to wait. The computer itself is not held by the limit of 50. The address comes from `X-Forwarded-For` as set by nginx, never from a header a visitor can choose.

## Totals and export

- Period (months) and vendor decide the total and the export. Search, status and order only change the list.
- Only confirmed receipts count, by receipt date, with the amounts that go into the sheet. The page says how many are not confirmed.
- The first page opens with this month. The period goes by the date on the receipt, so something just added may belong to another month: a notice above the list says how many expenses are outside the period, with a link to all.
- CSV: the rows and columns of the sheet, UTF-8 with a byte order mark so that Excel shows Thai. Document numbers are written as `="0012"`, or Excel would change them; texts starting with `=`, `+`, `-` or `@` get a `'` in front, or Excel would run them as formulas.
- PDF: the PDFs of the receipts one after the other, by date, with a bookmark for each.

## Build order

1. **Skeleton**: app, database, jobs, categories, mobile layout, and a small trial of picking your spreadsheet. *Done when* it opens on your phone through the tunnel and can write one test row.
2. **Photos**: upload, outline detection, corner editor. *Done when* all 8 samples are straightened, with at most a manual fix on Tops and Makro page 2.
3. **Reading**: AI call, parsing, checks. *Done when* the 7 receipts give the totals in the table above.
4. **Review**: editing, vendor names remembered by tax ID, discount and VAT choices, category totals, receipt list, delete. *Done when* Makro gives 290 / 663.50 / 54.
5. **Proof and PDF**. *Done when* a confirmed receipt gives one PDF with its pages and proof, and a changed proof changes the PDF.
6. **Google Sheets**. *Done when* sending twice, and sending after an edit, leaves no duplicates.
7. **Google Drive**, then the background service.

Steps 1-4 are usable without Google. Tests use a fake AI and a fake Google, so they cost nothing.

## Not in the MVP

Multiple users and roles, offline use, a native app, several receipts in one photo, reports and
charts, other currencies, and learning categories from
your past corrections (a good first addition afterwards).

## Decisions

Made 2026-12-31:

1. Runs on your Windows PC, reached through your Cloudflare Tunnel (changed from Tailscale).
2. Personal Google account.
3. Writes to your existing spreadsheet, not a new one.
4. One sheet row per item.
5. Starting categories: ครัว, ขนม, เครื่องปรุง, น้ำตู้แช่; editable in the app.
6. Files stay on the laptop until you delete them in the app. Deleting never touches Google. See [Deleting](#deleting).
7. Delivery orders count as expenses, dated by order date.
8. Handwritten reference numbers go in the note.
9. The sheet tab is `transaction`: created if missing, appended to if it exists.
10. The app never removes sheet rows. A removed item gets amount 0, and edits are carried over on resend.
11. The app has a sign-in with one account and no roles (changed from "no login").
12. Deployed on a Linux server with nginx and supervisor (changed from starting with Windows). Cloudflare is "DNS only" there, so it protects nothing.
13. A payment slip alone is enough for an expense; several slips are several expenses. An online order has the platform as its vendor ("Shopee", "Lazada"). See [Expenses without a normal receipt](#expenses-without-a-normal-receipt).
