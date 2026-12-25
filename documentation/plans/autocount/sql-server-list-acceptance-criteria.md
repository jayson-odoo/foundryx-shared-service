# AutoCount servers inside our network: acceptance criteria

Lane AUTOCOUNT-HOSTS-AGAIN. The network fixes of #452 come back; the list of allowed AutoCount servers moves into the
database, reports first, and refuses only once a person turns that on. Names here are made up.

| Id | Layer | Given / When / Then |
|---|---|---|
| AC-1 | [BE] | Given a writing company saved with a private address that is not on the list and the switch off, when the release check runs, then it answers OK. With refusing as the default the test fails. |
| AC-2 | [BE] | Given the switch on, when that address is saved, tested or connected to, then it is refused; once it is on the list, all three work. |
| AC-3 | [BE] | Given a connection in use that is not on the list, when the switch is turned on (or, while on, its server is taken off the list), then the save is refused, names the connection and changes nothing. |
| AC-4 | [BE] | Given two running workers, when the list or the switch changes, then the next connection in each follows it, with no restart. |
| AC-5 | [BE] | Given a tenant admin, when they call any route of the entry, then they get 403 or 404 and it is never listed or offered. A row planted in a tenant is never read. |
| AC-6 | [BE] | Given the list cannot be read and this process has read none before, then a private address is refused (never let through); a public one still connects. |
| AC-7 | [BE] | Every test of #452 passes. Those that set the environment name now set the list; those that expect a refusal turn the switch on. |
| AC-8 | [BE] | Given a sign-in, invite, reset, embed or shared link made by the old token library, when it is opened after the change, then it works. |
| AC-9 | [BE] | Given a body over 1 MiB without a sign-in, then it is refused before it is read, except on the named upload routes; signed-in uploads keep their limits. |
| AC-10 | [BE] | Given a made-up server name, when the guard refuses or reports it and when the release check fails, then the name is in no log line, error or output. |
| AC-11 | [BE] | The release check prints a company id and one of OK, NO_CONNECTION, HOST_REFUSED, HOST_NOT_FOUND, CONNECT, QUERY, READ_FAILED. Every failing word still fails the release. |
| AC-12 | [BE][FE] | The entry lists each saved connection that would be refused: company, connection, server, in use or not. Allow puts that server on the list; the row goes away. Allow is refused when the server changed since it was shown, and is not offered for a name that is not found or a text that is not one server. |
| AC-13 | [BE][FE] | History on the entry says who changed it, when and which field, never a server. |
| AC-14 | [FE] | The entry works at 1280 and 375 px. The whole server text stays in view beside Allow at every width and scroll position, on more lines when it is long; the Server column cannot be hidden, moved, resized or unpinned. On a phone the company is also under the server, and the other columns can be read by scrolling inside the table; a long connection name wraps and is never cut. The Server column's menu offers no Move. |
| AC-16 | [BE] | Given the switch on, when a host text holds anything but one server name or address (with an optional instance), then it is refused at save, test and connect. |
| AC-17 | [BE] | Given a process that has read the list, when a later read fails, then the list and switch read last still count: a remembered "off" counts for 10 minutes after that read, then a server not on the remembered list is refused; a remembered "on" has no limit. A failed read never starts the 10 minutes again. This and every change to the list also hold for the next connection of a run already in progress. A change saved after that read counts from the next read that works. With reads side by side, the one that started last is kept. |
| AC-18 | [BE][FE] | The entry is called "AutoCount servers" and is not cut in the phone heading. A deploy renames an entry that still has the first shipped name; a name somebody typed stays. |
| AC-15 | [BE] | The entry cannot be disconnected while the switch is on. |
