# Studio slice 7: AI room picture - acceptance criteria

Card: `s7-ai-room-picture-card.md`. Ruled: the card stands as recommended (owner 25 Dec).

- AC-1 [BE] Given a tenant with no settings row, when the providers are read, then `available` is false; starting a picture is refused; no job row and no outside call is made.
- AC-2 [BE] Given the switch on but no usable Gemini connection of this tenant, then the same as AC-1.
- AC-3 [BE] Given the switch and connection on, when a CRM user of the design's company starts a picture, then 202 and a job; reading it later gives the picture.
- AC-4 [BE] Given a guest token, on its own design or another, then 403. Given another company or tenant, then 404.
- AC-5 [BE] Given the design at its cap, or the tenant at its daily cap, or the person at 5 this hour, then 429 with a plain sentence, no call and no row.
- AC-6 [BE] Given two starts at once on the last place (Postgres), then exactly one job.
- AC-7 [BE] Given a paid call, then its row exists and is committed before the call, with design, person, provider, model, planned cost and time; afterwards it holds the real cost.
- AC-8 [BE] Given a timeout, an error or an answer with no picture, then the job fails with a plain sentence, the cost stays, and exactly one call was made.
- AC-9 [BE] Given a design and products whose names hold instructions, then none of that text is in the request sent.
- AC-10 [BE] Given a finished picture, then no product pixel differs from the 3D view.
- AC-11 [BE] Given an answer that is not a picture, is too big in bytes or pixels, or holds only a web address, then the job fails and nothing is fetched or stored.
- AC-12 [BE] Given any failure, then the key is in no log line, error, job row or answer.
- AC-13 [BE] Given a waiting picture job, then the pull worker's claim never returns it. Given the switch turned off meanwhile, then no call is made.
- AC-14 [BE] Given a settings save that does not name the new fields, then they keep their values.
- AC-15 [FE] The settings page has the switch, the connection picker and this month's count and cost (a row each), at 390 and 1280. A long
  connection name wraps in the closed picker. One line says what is new until the person closes it.
- AC-16 [Fork] The panel shows every state of the mock at 390 and 1280, with one main button and the one-time hint.
- AC-17 [T] The migration runs up, down and up again on Postgres with one head.
- AC-18 [BE] Given a picture job whose worker died, when the lease sweep runs, then the job is failed, its cost stays, and no second call is ever made.
- AC-19 [T] Turning "AI room pictures" on or off, or changing its connection, keeps who, when, old and new in the
  database. The gear menu > History shows it, to people who may manage the settings, for their own workspace only.
