# AutoCount servers inside our network: plan

Why: #452 stopped the release because one saved server was not on a list that lived in the environment (#455 reverted it).

- One row in `connections` of the platform tenant, provider `autocount_sql_hosts` (`platform_only`), config `hosts`
  (one `host` or `host:port` per line) and `refuse` (`on` / `off`). Bootstrap adds it, switched off, if it is missing.
- `modules/autocount/sql_source/host_list.py` holds the provider and `load_policy()`, read on every connection.
  No row = the relay name only, not refusing. A failed read = what this process read last (an "off" for 10 minutes only, then refusing);
  nothing read yet, or a saved value the code does not know = the relay name only, refusing.
- `host_guard.check_sql_host` applies the block rule of #452. Refusing off: connect by name as before and mark it.
- `services/sql_host_service.py` lists what would be refused and adds a server (Allow). Routes under
  `/autocount/sql-hosts`, platform tenant plus `integrations.manage`.
- The integration service asks a provider before a save (`check_change`) and a disconnect (`check_disconnect`).
- `platform_only` and the connection history are the code of #464, taken as they are, with its migration
  `connection_events` (one new empty table). Whichever pull request merges second drops its copy.
