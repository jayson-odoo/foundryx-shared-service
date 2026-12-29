# SHARED-SERVICE-FOLLOW-UP: behaviour card

| Finding | What goes wrong | Example | What will happen |
|---|---|---|---|
| F15 | A downloaded list can run a formula an outsider typed | A form answer `=HYPERLINK(...)` becomes a live link in Excel | It opens as plain text |
| F172 | A customer goes to the CRM without payment terms | The CRM restarts during a sync; a change from 30 to 60 days is lost | The customer waits and goes complete on the next run |
| F1326 | Brands and branches are marked sent although nothing reached the CRM | The CRM restarts during a sync; a new brand never arrives | They wait, the task says why, and the next run sends them |
| F50 | Old share links can be read in a copied backup | Someone with a backup opens a shared folder | The backup holds no usable link; old links still open |
| F348 | Limits count Cloudflare, not the visitor | One person's 20 wrong passwords lock out others | Each visitor has their own count |
| F246 | Anyone can download our server images | `docker pull` works without an account | Steps and a safe deploy are ready; the owner turns the switch |
| F61 | The phone Documents list shows no names | Only tick boxes show | The name fills the row |
| F267 | The tenant page menu lacks Suspend and Archive | Staff go back to the list to suspend | The page has the same actions as the list |
| F74 | The embedded Feedback page asks for settings it may not read | Six refused requests per load | It does not ask |
| F309 | A list forgets its sort and filters on reload | Sort by date, press reload, the sort is gone | The address keeps them; the link can be shared |
| F305 | A role's user list scrolls sideways on a phone | 530 px on a 375 px screen | Two short lines per user |
| F331 | A refused timed action starts with "409:" | "409: Turn off the module first." | "Turn off the module first." |
| BD5 on #508 | Two exports write their file while the page waits | 20,000 shared links keep the page busy for minutes | A job writes it; My downloads shows it when it is ready |

## Questions
1. F246: when does the image repository become private? (a) the owner follows DEPLOY.md "Private images" after this
   deploy, (b) leave it public. Recommendation (a). The source code repository on GitHub is public too, so (a) alone
   hides little.
2. F253: this and last financial year or half year need the CRM to compute them. (a) one lane for both sides after
   #465, (b) leave it. Recommendation (a).
3. F210 and F170: (a) a separate CRM lane, (b) leave them. Recommendation (a).
4. F50: (a) drop the emptied columns in the next release, once production shows none left, (b) keep them empty.
   Recommendation (a).
