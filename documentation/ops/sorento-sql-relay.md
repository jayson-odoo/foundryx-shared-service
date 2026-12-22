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

The backend refuses a SQL source host that is, or resolves to, a private, loopback, link-local or metadata address, at save and again before every connection (FOSS-22). `host.docker.internal` resolves to the gateway, a private address, so it is listed in the operator setting `AUTOCOUNT_SQL_ALLOWED_HOSTS` (compose default `host.docker.internal`; comma list of `host` or `host:port`). Production should narrow it to `host.docker.internal:<sql-port>` (GitHub variable `AUTOCOUNT_SQL_ALLOWED_HOSTS`, rendered by deploy.yml). Local dev on the VPN adds `<sql-host>` to the same setting in its `.env`. Tenants cannot edit it, and an allowed name does not allow its address typed as a literal. The connection is pinned to the checked address: PostgreSQL keeps the name (libpq `hostaddr` carries the address, so TLS and SNI still see the name), while SQL Server and MySQL connect to the address itself. A hosted SQL Server or MySQL that routes or checks its certificate by server name (for example an Azure SQL gateway) therefore needs its name on the allowlist, which connects by name without pinning.

## Runbook

- After a host reboot: the VPN and relay units come back alone. Run Test connection once.
- After `docker compose down` + `up`: the network is recreated with the same gateway and the relay reconnects by itself. Nothing to edit.
- Health: check the relay unit's status and the VPN client's network list.
- Container-side probe: `docker exec <backend-container> python -c "import socket;socket.create_connection(('host.docker.internal',<sql-port>),5);print('ok')"`
