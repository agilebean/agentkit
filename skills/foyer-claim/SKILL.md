---
name: foyer-claim
description: Build a Foyer Global Health reimbursement claim from the receipts of one doctor's visit or one prescription. It finds the day's scans in Evernote, sorts the pages by provider, puts a patient's note page in front that lists each invoice with its price and the total, orders the medical receipt before the prescription and the pharmacy invoices, names the file after the visit date and its amount, and saves it to the claims folder. Use when the user went to a doctor or a pharmacy, asks to file, assemble or sort claim receipts, mentions the claims folder, or asks which scan belongs to which doctor.
---

# foyer-claim

One claim is one PDF per provider. The insurer gets one file per doctor or
prescription, and its first page says what the invoices inside are and what
they add up to, so nobody has to add them up from the scans.

Page order inside the file: the note page, then the medical receipt, then the
prescription, then the pharmacy invoices. The medical receipt comes first
because it names the clinic, the date and the amount the insurer books the
claim under.

## Step 1: find the scans

The scans arrive in Evernote from the Scannable app as notes titled
"Scannable Document". Search with the MCP, never the app by hand:

```
search_notes({query: "Scannable Document", sortBy: "created", clientTimeZone: "Asia/Seoul"})
```

Take the ones created on the visit day. `created:` needs the client time zone,
so pass `Asia/Seoul`; the timestamps returned are UTC, and 14:31 in the note is
05:31Z, which is what the timestamps show.

## Step 2: read every page

Each note holds one PDF. `get_note` lists `resources[]` with the hash; take the
`downloadUrl` from `get_attachment` and download it at once, because the URL
lives five minutes. Render each page to PNG at 150 dpi with PyMuPDF and read
it, page by page. Each page is one of four kinds.

A medical receipt (MEDICAL RECEIPT, 진료비 계산서·영수증) names the clinic, the
service date, the itemized lines, the total, the physician and licence, and it
holds the clinic stamp.

A medical certificate (MEDICAL CERTIFICATION) gives the diagnosis codes, the
treatment given and the proposed treatment. Not every visit produces one.

A prescription (처방전) names the issuing clinic under 발행기관, the prescriber's
name and licence, and the medicine lines.

A pharmacy statement (Pharmacy Statement & Receipt (Patient Use), 복약지도,
약제비 계산서·영수증) gives the medicine name, the days supplied and the amount
paid. This page does not name the prescriber. The clinic comes from the
prescription or from the 약제비 계산서's 병원명 line, so pair the pharmacy pages
with that clinic and never infer it from the medicine.

## Step 3: sort the pages by provider

A day's scans usually hold two providers, and a pharmacy batch can hold
receipts of several earlier prescriptions. Before grouping, check each receipt
against the claims already on file: the same date and amount already inside a
claim is the same receipt, and it stays out, or the insurer pays it twice.
Name the source of that check when reporting, which earlier file or claim.

The physician printed on the receipt and the doctor who wrote the prescription
are sometimes two different people at one clinic. Credit the diagnosis to
whoever signed the certificate, and leave the receipt as it is.

## Step 4: write the note page

Build it with `claim_pdf.py` (in this folder) from a JSON spec; the script lays
out the page and appends the scans in the order the spec lists them:

```
python3 claim_pdf.py spec.json out.pdf
```

```
{
  "rows": [["Patient", "<NAME>, born <YYYY-MM-DD>"],
           ["Clinic", "<clinic, street address>"],
           ["Physician", "<name, MD (license N)>"]],
  "invoices": [["Medical receipt, <treatment>", "<YYYY-MM-DD>", "208700"],
               ["Pharmacy invoice, <what>", "<YYYY-MM-DD>", "10000"]],
  "total": "218700",
  "blocks": ["A paragraph on what the invoices cover.",
             "The follow-up paragraph, when a diagnosis is needed:",
             {"codes": [["H04.11", "Dry-eye syndrome"], ...]},
             "A closing paragraph."],
  "pages": ["receipt.pdf", "prescription.pdf"]
}
```

The page reads, in this order: the title `PATIENT'S NOTE ON THE ENCLOSED
INVOICES`, the patient/clinic/physician rows, the invoice table with one row per
invoice (what it is, its date, its amount), the total in bold, then the
paragraphs. The spec takes plain digits and the script prints them with the
separator the receipts use.

Write one sentence that says what the invoices cover. It is either one visit,
with the treatment at the clinic and the medicine dispensed the same day, or a
prescription whose consultation and filling fall on different days. Give both
dates.

A visit with no certificate of its own takes the diagnosis from the provider's
previous claim, which is the same clinic's earlier certificate. Write the
paragraph that says this invoice is a follow-up of that diagnosis.
Name the certificate's date, number and signing physician, then the codes.
Close with the line that the certificate went with the earlier claim, so the
diagnosis is already on file. A claim for a prescription only, such as a
statin refill, needs no diagnosis and gets no code block.

## Step 5: name the file

`YYYY-MM-DD <what> KRW <amount>.pdf`, dated with the **first receipt in the
package**, which is the doctor visit, even when the pharmacy filled the
prescription days later. A claim whose consultation was on 2026-11-24 and whose
medicine was dispensed on 2026-11-27 is named 2026-11-24.

The amount follows the provider's own earlier files, which are in the claims
folder and in `_processed`: a clinic claim has the medical receipt's amount
(the eye clinic's 254860 and 208700), while a claim built from a prescription
and its pharmacy invoices has the sum of its invoices. Look for the provider's
earlier names before choosing, and follow them.

## Step 6: verify

Reopen the PDF and check the page count against the pages you meant to insert,
then render page one and read it: the table, the total and the paragraphs must
all be on it, and nothing may run off the page. Page sizes stay as scanned
(a prescription or a receipt strip is narrower than A4), and a page is never
scaled to fit.

## Step 7: file it

Save both to `~/Documents/Invoices/foyer_claims`. The claims folder keeps what
has not been submitted yet; once a claim is submitted, its file moves to
`~/Documents/Invoices/_processed`, together with the older ones still sitting
in the claims folder. The submission script picks the newest PDF in the claims
folder, so a stale file there is a claim that can be sent twice.

## Step 8: replace the scans with the claim in Evernote

The scans were temporary. Each claim becomes one note in the Health notebook,
titled exactly as the file, and every Scannable note whose pages it holds is
deleted.

- Build the note with `note_build.py init --as-is <draft.md> --title "<the file
  name without .pdf>" --notebook Health`, then `next` until PASS, then `write`
  and run the one execute call it prints. That call creates the note, uploads
  the PDF, reads the note back and checks each file's MD5.
- The draft opens with the PDF on a line of its own:
  `![claim](</absolute/path with spaces.pdf>)`. The angle brackets are required.
  Without them a path with a space stays literal text and no attachment is
  made: on 2026-11-29 both claim notes arrived with the path written into the
  body and an empty `resources[]`.
- Under it, one `## Invoices` section with a single sentence that opens on you
  and gives the amount: "You paid KRW 218700 on 2026-11-27: KRW 208700 for the
  IPL treatment and KRW 10000 for the eye drops." The gate needs a heading and a
  sentence there; a heading over a bare list fails T13.
- Verify the read-back before touching the scans: `resources[]` holds the PDF
  with the file's byte size and the body has one `<en-media>`. An empty
  `resources[]` means the path went in as text.
- Then delete the scans: every note titled "Scannable Document" whose pages the
  claim PDF holds, including one scanned on an earlier day when its receipt is
  now page 1 of the claim. `delete_note` moves them to the trash; `get_note`
  then shows `active: false` and a `deleted` time, while a title search can
  still list them for a minute.

## Report

Say which provider each page went to, the invoice lines and the total, what
stayed out and why (already claimed), the file names, the note made and the
scans deleted. One line per claim.
