# FOSS-26 file outputs: hand test

## URL
crew test copy

## Setup
1. Sign in as the tenant Admin.
2. Have one published public form with a short-text field "Note", and pin "Note" as a Submissions column.
3. In Drive, have a folder with two files you can rename.

## Steps
1. Open the public form link in a private window and submit Note = `=1+1`.
2. Submit again with Note = `@SUM(1)`, then once more with Note = `-5`.
3. Back in the app, open Forms, open the form, open the Submissions tab, click Export, then click Export in the dialog.
4. Open the downloaded CSV in a spreadsheet app.
5. In Drive, right-click the first file, choose Rename and name it `..\..\notes.txt`; rename the second file to `Laporan bulanan.txt` the same way.
6. Tick both files, right-click, choose Download ZIP, then open the Downloads drawer in the header and click Download.
7. Extract the ZIP into an empty folder.

## Expected
- Step 3: a CSV file downloads (no error toast).
- Step 4: the Note cells read `=1+1` and `@SUM(1)` as text (shown with a leading apostrophe in the raw file), no cell computes to 2; the `-5` cell reads `-5` with no apostrophe.
- Step 7: every extracted file sits inside the empty folder; the first file is named `notes.txt`; the second is named `Laporan bulanan.txt` exactly.
