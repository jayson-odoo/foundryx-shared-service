# AutoCount print door contract (lane SS-PDF-DOOR)

The small web service on the AutoCount PC that draws a sales document with AutoCount's own report layout and
hands back the PDF. The AutoCount vendor's API or a helper of ours can provide it; both follow this contract.
The shared service calls it through the company's AutoCount connection (setting `printDoorUrl`; see
`57-autocount-write-qtso-contract.md` section 1b for what the shared service then answers).

Same transport as the AutoCount API: https. The API key header comes as on the vendor's other reads: only when
the connection that carries the door has "Send API key on reads" set to Yes, and only to a door on that
connection's own host. A door that requires the key needs that setting set to Yes on the connection (it is No
by default); otherwise every call arrives without the key.

## `GET /DocumentPDFbydockey`

Query: `DocType` = `IV`, `CS`, `CN` or `DN` (sales invoice, cash sale, credit note, debit note), `DocKey` =
the AutoCount document key (integer), `ReportName` = the layout name (optional; the door's own default when
absent).

- `200` with the PDF bytes: body starts with `%PDF-`, `Content-Type: application/pdf`,
  `Content-Disposition: attachment; filename="<DocNo>.pdf"` (the document number; the shared service uses it
  as the download name). At most 10 MB, answered within 60 seconds.
- `404` when no such document (or no such `DocType`) exists in the book.
- `400` when `ReportName` names a layout the door does not have. Never a 5xx for a caller's typo: the shared
  service counts every 5xx toward the safety stop of the company's scheduled sync.
- Any other status is read as the door being unavailable.

The door only reads and prints; it never changes a document.

## `GET /DocumentPDFLayouts`

Query: `DocType`. Answers `200` with a JSON array of the layout names available for that type, for example
`["Invoice Standard", "Invoice Tax"]`. Used to choose each company's default layout.
