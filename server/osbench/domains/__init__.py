"""Per-industry data modules for the industries added after bank (docs/retail/DESIGN.md).

Each module (`retail`, and `hotel` to come) offers the same entry points, so the shared scripts can
drive any of them:

  baseline(conn, business_date, seed)  writes the published starting state of `<domain>src` for that
                                       business date (all six schemas, in one transaction)
  events(conn, rng, now)               writes one business event; returns (kind, ref)
  Generator                            the live stream: next_kind() and event(kind), as for bank
  reference_view(conn)                 what Tapstate's view must hold, computed from the sources
  load_warehouse(view_db, wh_db, at)   the nightly copy of the view
"""
from importlib import import_module


def module(domain: str):
    """The data module of a domain added after bank."""
    return import_module(f"osbench.domains.{domain}")
