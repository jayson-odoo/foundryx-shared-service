# AutoCount simulate mode (per company)

Lane: SS-AUTOCOUNT-SIMULATE. Plan stub - filled in as the build lands.

Goal: a per-company switch in the shared service. When ON, every AutoCount read/write
route answers from the in-memory fake vendor instead of the AutoCount (hapi) client,
with the exact same response contract. OFF by default; refuses to turn on in prod.
