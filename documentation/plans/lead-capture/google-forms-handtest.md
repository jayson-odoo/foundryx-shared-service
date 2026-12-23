## URL
crew test copy

## Setup
1. The test copy runs with a non-production environment name (for Practice), with a Celery worker and beat running (for the five-minute checks in step 7).
2. You can sign in as a platform operator and as an admin of a company with Lead Capture installed (App Store, Lead Capture, Install; a fresh database has only Omnichannel).

## Steps
1. As the platform operator open Settings, Integrations. Press Connect integration, choose Google Forms.
2. Set Offer Google Forms to Practice and press Create integration. Run Test connection from the menu.
3. Press Edit, set the switch to On, type `1-a.apps.googleusercontent.com` as the Client ID, leave the two keys empty and press Save integration. Press Cancel. Open the History tab.
4. As the company admin open Settings, Integrations and look for Google Forms.
5. Open Lead Capture, Sources. Press Create (the setup opens in its own window), choose Google Forms, press Continue with Google.
6. Pick a sample form, press Connect form, then Done.
7. In the new source's menu press Import earlier answers. After a minute open Lead Capture, Leads.
8. As the operator press Edit, set the switch to Off and press Save integration. As the admin open Sources, open the menu of the Google Forms source, then press Create.
9. As the operator disconnect the Google Forms integration. Repeat steps 1, 2, 5 and 6 at phone width.
10. [mac-only] With the real Google app: set the switch to On, fill in the Client ID, Client secret and Picker API key, save, run Test connection.
11. [mac-only] Connect a real form with one old answer, send a new answer, wait five minutes.
12. [mac-only] Delete a mapped question from the form and wait five minutes.
13. [mac-only] Change the Client ID, Client secret and Picker API key to another Google app of ours and wait five minutes. Then reconnect the source and send a new answer.

## Expected
- Step 1: the page shows the origin and the redirect address, each with a copy button; at phone width both can be read in full.
- Step 2: "Practice mode: sample forms only, Google is not used."
- Step 3: "Client secret is required." and "Picker API key is required.", with the cursor in Client secret and its message on the screen; nothing is saved. History has one row with your name and "Connected"; no key anywhere.
- Step 4: Google Forms is not in the company's list, nor offered to connect.
- Step 6: a summary names the form; the source is Live in the list without a test lead.
- Step 7: two sample leads are in Leads at first, on the Google Forms channel; Practice adds one more at the first five-minute check, and no more after that. Name, Email and Phone show "-": no field map was made for this form.
- Step 8: the source's status reads "Switched off" and Import earlier answers is gone (with nothing left to offer, the row has no menu). Google Forms is no longer offered under Create. Facebook and Google Ads are as before.
- Step 10: Test connection says it worked, or names the field that is wrong.
- Step 11: only the new answer arrives as a lead.
- Step 12: the source's status reads "Question removed"; leads keep arriving.
- Step 13: the source's status asks to reconnect; after reconnecting, the new answer arrives.
