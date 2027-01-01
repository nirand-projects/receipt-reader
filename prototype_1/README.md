# Receipt reader (prototype_1)

Reads receipts from phone photos into Google Sheets and Drive. Design: [`_note/design.md`](_note/design.md).

Built so far:

1. Mobile layout, categories, background jobs, and the connection to your spreadsheet with a test row
   (not yet tried with a real Google account).
2. Receipts with one or more photos: automatic outline and straightening, corner editor, turn, reorder, remove.
3. Reading with AI: vendor, date, items, categories, discount, VAT, with checks that everything adds up.
   Needs `APP_AI_API_KEY` (OpenRouter) in `.env`.
4. Review: correct what was read next to the photo, settle discount and VAT, totals per category, confirm.
   Confirming teaches the app the vendor (by tax ID) and the category of each item; see the page **Known**.
   The list of receipts can be searched and filtered.
5. Proof of payment (photo, screenshot or PDF; also after confirming) and one PDF per confirmed receipt.
6. Google Sheets: **Send to Google Sheets** on a confirmed receipt. Sending again updates the same rows; a removed
   item gets amount 0; nothing is ever deleted there.
7. Google Drive: **Send PDF to Google Drive** puts the PDF into `Receipt reader/<vendor>/<year-month>/`. Sending again
   replaces the same file. Its link goes into the sheet's `PDF link` column. You may rename or move the folders.
8. Sign-in: one account, created on the command line. Nothing but the sign-in page opens without it.
9. First page: total expense of a period (this month, 2 or 4 months, any range of months), per month and per vendor,
   and an export of the same selection as CSV for Excel or as one PDF. Only confirmed receipts count.
10. Expenses with only a payment slip: **Payment slip only** on the first page. Each slip is read at once and becomes one expense.
11. Online orders (Shopee, Lazada and others): **Online order** on the first page, with all screenshots of one order.
    The vendor is the platform, the shop is in the note, and the order total counts.
12. Cash without any document: **Enter by hand** on the first page. Its PDF is a page with the details.

For a server: [`deploy/`](deploy) has the configs for supervisor and nginx. Open points: [`_note/todo.md`](_note/todo.md).

## Run

```
cd prototype_1
uv run python -m app.main      # http://127.0.0.1:8010
uv run pytest                  # tests; they use a fake Google and a fake AI, and cost nothing
```

Data (database, Google sign-in, later the photos) is in `prototype_1/data`, or `APP_DATA_DIR`.

## The account

In `prototype_1`, on the computer where the app runs (the app may be running):

```
uv run python -m app.account create      # asks for a username and a password (at least 10 characters)
uv run python -m app.account password    # a new password, e.g. a forgotten one; signs out all browsers
uv run python -m app.account show        # the username
```

Until there is an account, nobody can sign in. A phone stays signed in for 30 days. After 5 wrong passwords an
address has to wait 15 minutes. For scripts: `create --username NAME --password-stdin`.

## Connect Google (once, on the PC)

1. Signed in with the Google account that owns the spreadsheet, open
   <https://console.cloud.google.com/auth/overview/personal>. This makes a project and a client in one go,
   of the type **Personal**: only your account can sign in, there is no review by Google, and the sign-in does
   not expire after 7 days as in "Testing". The type of a project cannot be changed later.
2. Create a new project there and choose the application type **Desktop app**.
3. Copy the client ID and the client secret at once: the secret is shown only this one time.
4. In the same project, enable **Google Picker API**, **Google Sheets API** and **Google Drive API** (under
   APIs & Services > Library; Drive is for a later step).
5. Put the client ID and secret in `.env` (see `.env.example`) and restart the app.
6. Open <http://127.0.0.1:8010/settings> on the PC, press **Connect and choose spreadsheet**, sign in and pick your file.
   It must be a Google Sheet; an Excel file stored in Drive is not listed.
7. Press **Write test row**, twice: the second time it must say that the same row was updated.

The app gets access to that one spreadsheet and to files it creates itself, nothing else in your Drive.

## Use it from the phone (Cloudflare Tunnel)

1. **First create the account** (above). The tunnel address is public, and the sign-in is what protects it.
   Optional second protection: in Cloudflare Zero Trust, under **Access**, add a self-hosted application
   for the host name, with a policy that allows only your email.
2. In `.env` (repository root or this folder): `APP_ALLOWED_HOSTS=<your host name>`, `PORT=8010` and `CF_TUNNEL_TOKEN=...`.
3. Start the app, then in the repository root: `docker compose -f docker-compose-tunnel.yml up -d`.
4. Open the address on the phone.

**Give this app its own tunnel** (its own token). Cloudflare spreads requests over all containers that
use the same token, so sharing one with another app sends part of the requests to that app.

"Unknown host name" means the name is missing from `APP_ALLOWED_HOSTS`, or the app was not restarted.
Google sign-in still has to be done on the PC, at <http://127.0.0.1:8010/settings>.

## On a Linux server (nginx, supervisor)

From a fresh clone to a running app, with updates, backups and common problems:
[`_note/deployment.md`](_note/deployment.md). The configs are in [`deploy/`](deploy).
