# AutoCount SQL Server connectivity (VPN + host relay)

How the production backend reaches an AutoCount Microsoft SQL Server on a private LAN. Host names, addresses, network ids and the host-side unit are kept in private ops notes.

## Topology

```
backend / celery container
   -> host.docker.internal:<sql-port>   (the pinned compose-network gateway)
   -> relay service on the host
   -> VPN network <vpn-network-id>
   -> <sql-host>:<sql-port>             (SQL Server, named instance <instance>)
```

- Named instances use dynamic ports: always configure host and explicit port.
- Never use `host\instance` in the integration: SQL Browser does not traverse the tunnel, and the driver URL path mangles `host\instance:port`.
- The Windows side is not ours. VPN members are authorized by the network admin.
- Containers hand the connection to the host, which reaches the SQL Server over the VPN.

## What is pinned in this repo

`docker-compose.yml`:
- `foundryx_ss_network` has a fixed `ipam` subnet and gateway, so a `docker compose down` recreates the network with the same gateway.
- `x-backend-base` adds `extra_hosts: host.docker.internal:host-gateway`, so the integration's Host field is a name, never a Docker-assigned IP.

## Host-side unit

A systemd unit on the server runs the relay, bound to the gateway only, and restarts on its own. Its definition is in private ops notes.

## Integration config

| Where | Host | Port |
|---|---|---|
| production | `host.docker.internal` | `<sql-port>` |
| local dev on the VPN | `<sql-host>` | `<sql-port>` |

Provider `sql_database` (type `erp`), read-only login.

## Servers inside our network

A platform operator keeps the list on Settings > Integrations of the `platform` workspace, entry **AutoCount servers** (right `integrations.manage`). It needs no deploy and no restart: every connection reads it again. Tenants never see it.

- **To allow a server:** open the entry, tab **Not on the list**, check that the server is ours, press **Allow**. Or press Edit and add a line: `host` (any port) or `host:port`. A name that is not found has no Allow, because where it points is not known: correct the connection, or add the name yourself. A listed name is trusted wherever it points, so list a name only when we control it, otherwise its address. The list starts with `host.docker.internal`, the relay; narrow it to `host.docker.internal:<sql-port>`.
- **Refuse servers that are not on the list** is off when it ships: such a server works as before and shows on the **Not on the list** tab. It cannot be turned on while a connection in use is not on the list; the message names the connections. Way back: turn it off.
- With it on, a host that is, or resolves to, a private, loopback, link-local or metadata address and is not on the list is refused at save, at Test connection and before every connection. An allowed name does not allow its address typed as a number.
- With it on, a connection to a server outside our network goes to the address that was checked: PostgreSQL keeps the name (libpq `hostaddr`, so TLS and SNI still see it), SQL Server and MySQL connect to the address itself. A hosted SQL Server or MySQL that routes or checks its certificate by server name (for example an Azure SQL gateway) needs its name on the list before the switch goes on, which connects by name.
- If the list cannot be read, each process goes on with the list and switch it read last. On stays on. Off counts for 10 minutes after that read, then servers not on the list are refused until the list can be read again. A process that has read nothing yet connects only to the relay and servers outside our network.

The release check `check-line-notes` prints a company id and one word (or one line `error: <kind>`, and stops, when the check itself could not run):

| Word | Meaning | Release |
|---|---|---|
| `OK` | the line notes database answered | goes on |
| `NO_CONNECTION` | the company has none set | goes on |
| `HOST_REFUSED` | the switch is on and the server is not on the list: allow it | stops |
| `HOST_NOT_FOUND` | the server name does not resolve | stops |
| `CONNECT` | no answer, or the login or database name was refused | stops |
| `QUERY` | connected, but the `PO` / `PODTL` tables did not answer | stops |
| `READ_FAILED` | anything else, for example a stored password that cannot be read | stops |

## Runbook

- After a host reboot: the VPN and relay units come back alone. Run Test connection once.
- After `docker compose down` + `up`: the network is recreated with the same gateway and the relay reconnects by itself. Nothing to edit.
- Health: check the relay unit's status and the VPN client's network list.
- Container-side probe: `docker exec <backend-container> python -c "import socket;socket.create_connection(('host.docker.internal',<sql-port>),5);print('ok')"`
