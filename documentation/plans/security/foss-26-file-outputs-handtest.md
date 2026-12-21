# FOSS-26 file outputs: hand test

## URL
crew test copy

## Setup
1. Sign in as the tenant Admin.
2. Have one published public form with a short-text field "Note".
3. In Drive, have a folder with two files you can rename.

## Steps
1. Open the public form link in a private window and submit Note = `=1+1`.
2. Submit again with Note = `@SUM(1)`, then once more with Note = `-5`.
3. Back in the CRM, open Forms, open the form, Submissions tab, Export CSV.
4. Open the downloaded CSV in a spreadsheet app.
5. In Drive, rename one file to `..\..\notes.txt` (or upload a file with that name) and a second file to `Laporan bulanan.txt`.
6. Tick both files and Download as ZIP.
7. Extract the ZIP into an empty folder.

## Expected
- Step 4: the Note cells read `=1+1` and `@SUM(1)` as text (shown with a leading apostrophe in the raw file), no cell computes to 2; the `-5` cell reads `-5` with no apostrophe.
- Step 7: every extracted file sits inside the empty folder; the first file is named `notes.txt`; the second is named `Laporan bulanan.txt` exactly.
