# Host stand-ins

The screens use this repository's shared list, dialogs and hooks, and some of those reach for the
dashboard: its session, router, preferences and grace-window server. The published build swaps each
of those modules for the file here (`scripts/seams.mjs`), so nothing in `dist/` knows the dashboard.
The dashboard itself never loads this folder.
