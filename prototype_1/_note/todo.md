# To do

- [x] **1. Sort / filter receipts by vendor** (main page)
- [x] **2. Export by time and/or vendor**
  - Spreadsheet as CSV. UTF-8, so Thai opens in Excel without messy characters (needs the UTF-8 BOM at the start of the file, or Excel guesses the wrong encoding).
  - PDFs of the chosen receipts joined into a single PDF.
- [x] **3. Total expense every month, in big text on the first page**
  - Period filter: 1 month, 2 months, 4 months, or a custom range the user defines (such as month 1-4).
- [x] **4. Basic user login**
  - One company, one account for now. No roles in this MVP. Created on the command line.
  - Replaces the earlier decision to have no login in the app (see [design.md](design.md#sign-in)).

From feedback (see [design.md](design.md#expenses-without-a-normal-receipt)):

- [x] **5. Expense with only a payment slip**: read amount, date, recipient and the note; the user completes item and category.
  New column "Evidence" in the sheet and the CSV.
- [x] **6. Online orders** (Shopee, Lazada and others) from screenshots, with their own button
- [x] **7. Cash without any document**: enter everything by hand; a simple page in the PDF

Deployment (replaces "start with Windows"):

- [x] Configs for supervisor and nginx, and the steps in [deployment.md](deployment.md)
- [ ] Install on the Linux server and move the data
