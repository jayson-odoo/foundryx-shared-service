"""Events relay Service (EVENTS-E2-SS) - pass CRM events to EcoHub.

The Shared Service half of "Events E2": relays the CRM's signed
``event.changed`` signal to EcoHub, maps a CRM company code to a tenant, serves
the live standing back to the CRM (no bidder identity) and forwards EcoHub wins
to the CRM wins intake. Every outbound send sits behind a per-link switch that
is OFF by default. See documentation/plans/events-e2/.
"""
