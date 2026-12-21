# TAKEOVER-FOSS-NET hand test (FOSS-20, FOSS-22, FOSS-29)

Draft written before the code (owner R428). The red tests of this lane come from these steps.

## URL
crew test copy

## Setup
1. A test copy started with `ENVIRONMENT=staging` (crew test copies set it) and a second start with `ENVIRONMENT` unset.
2. A tenant admin login on the test copy with AutoCount installed.

## Steps
1. With `ENVIRONMENT` unset, open `<backend>/docs`, `<backend>/redoc` and `<backend>/openapi.json`.
2. With `ENVIRONMENT=staging`, open `<backend>/docs`.
3. Send a 2 MB JSON body to the public form submit route `POST <backend>/public/forms/default/<slug>/submissions` with a declared Content-Length.
4. Send the same 2 MB body chunked (no Content-Length).
5. Send a 900 KB JSON body to the same route.
6. In AutoCount, Companies, edit a company with a SQL source and set the host to `127.0.0.1`, then Save.
7. Set the host to `169.254.169.254`, then Save.
8. Set the host to a public database host name, then Save.
9. Print a template whose image block points at `http://127.0.0.1/x.png`.

## Expected
1. Step 1: each answers 404.
2. Step 2: the Swagger page loads.
3. Step 3: 413 before the body is read.
4. Step 4: 413 once the stream passes the cap.
5. Step 5: the route answers as before (not 413).
6. Step 6: refused with "The database host points at a private or internal address."
7. Step 7: refused with the same text.
8. Step 8: saved.
9. Step 9: the PDF renders with the image left out; no request reaches 127.0.0.1.
