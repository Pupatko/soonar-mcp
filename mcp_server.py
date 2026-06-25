"""
SoonaR MCP server (front door for Claude Desktop / Claude mobile).

This is a thin client: it exposes the SoonaR skills as MCP tools and calls the
HTTP API over the network with a token. It runs wherever Claude runs it (the
colleague's machine for Claude Desktop, or hosted for a remote connector), so it
holds no database and no secrets beyond the API token. Point it at a local API now,
at the VPS later, by changing SOONAR_API_URL only.

Setup (Claude Desktop, Windows):
  1) pip install mcp httpx
  2) Add to %APPDATA%\\Claude\\claude_desktop_config.json:
       {
         "mcpServers": {
           "soonar": {
             "command": "python",
             "args": ["C:\\\\Users\\\\damia\\\\Work\\\\Synculario X Claude X Postgres\\\\mcp_server.py"],
             "env": {
               "SOONAR_API_URL": "http://localhost:8000",
               "SOONAR_API_TOKEN": "<your API token from .env>"
             }
           }
         }
       }
  3) Restart Claude Desktop. The tools appear and Claude can call them in chat.

Env:
  SOONAR_API_URL    base URL of the SoonaR API (default http://localhost:8000)
  SOONAR_API_TOKEN  X-API-Key token (tenant)
"""
import os
from urllib.parse import quote

import httpx
from mcp.server.fastmcp import FastMCP

# SOONAR_* are the canonical names; the old SYNCULARIO_* are still read as a fallback.
API_URL = (os.environ.get("SOONAR_API_URL")
           or os.environ.get("SYNCULARIO_API_URL", "http://localhost:8000")).rstrip("/")
API_TOKEN = os.environ.get("SOONAR_API_TOKEN") or os.environ.get("SYNCULARIO_API_TOKEN", "")

# Transport: "stdio" (local Claude Desktop config) or "http" (remote connector / tunnel).
MCP_TRANSPORT = os.environ.get("MCP_TRANSPORT", "stdio")
MCP_HOST = os.environ.get("MCP_HOST", "0.0.0.0")
MCP_PORT = int(os.environ.get("MCP_PORT", "9000"))

mcp = FastMCP("soonar", host=MCP_HOST, port=MCP_PORT)


def _post(path: str, payload: dict) -> dict:
    headers = {"X-API-Key": API_TOKEN, "Content-Type": "application/json"}
    r = httpx.post(f"{API_URL}{path}", json=payload, headers=headers, timeout=120)
    r.raise_for_status()
    return r.json()


def _get(path: str) -> dict:
    r = httpx.get(f"{API_URL}{path}", headers={"X-API-Key": API_TOKEN}, timeout=30)
    r.raise_for_status()
    return r.json()


@mcp.tool()
def find_companies(sector: str | None = None, nace: str | None = None,
                   region: str | None = None, exclude_debt: bool = False,
                   min_revenue: float | None = None, min_trzby: float | None = None,
                   min_profit: float | None = None, min_growth: float | None = None,
                   growing: bool = False, text: str | None = None,
                   active_only: bool = True, filters: dict | None = None, limit: int = 20) -> dict:
    """
    Find Slovak companies in the internal database by criteria. Read-only.
    sector: business sector keyword (it, stavebnictvo, doprava, gastro, ...) -> matches ALL its
      NACE codes. Prefer this for vague terms; use list_sectors for options, or nace_lookup to
      resolve a specific activity ('softverove inzinierstvo') to real NACE codes.
    nace: a single raw SK NACE prefix (e.g. '62'). region: kraj (e.g. 'Bratislavsky').
    min_revenue/min_trzby/min_profit: EUR thresholds (min_revenue = cisty obrat).
    growing: only companies whose revenue grew year-over-year. min_growth: minimum YoY revenue
      growth as a fraction (0.1 = +10%). exclude_debt, active_only as flags. text: name match.
    filters: ANY other registry filters as a dict (see list_filters), e.g.
      {"max_revenue": 3000000, "has_vat": true, "legal_form": "a.s."}.
    Results include obrat, tržby, zisk, fin_year, prev_revenue, growth, IČ DPH/DIČ, debt,
    and `contact` (the company's statutory person / konateľ to call). Use lead_detail for
    the full list of statutory persons.
    """
    params = {"sector": sector, "nace": nace, "region": region, "exclude_debt": exclude_debt,
              "min_revenue": min_revenue, "min_trzby": min_trzby, "min_profit": min_profit,
              "min_growth": min_growth, "growing": growing,
              "text": text, "active_only": active_only, "limit": limit}
    params = {k: v for k, v in params.items() if v is not None}
    if filters:
        params["filters"] = filters
    return _post("/skills/fetch_companies", {"params": params})


@mcp.tool()
def create_contacts(icos: list[str] | None = None, nace: str | None = None,
                    region: str | None = None, exclude_debt: bool = False,
                    active_only: bool = True, limit: int = 5,
                    assignee_email: str | None = None, dry_run: bool | None = None) -> dict:
    """
    Find companies and create the new ones as CRM contacts with a follow-up call scheduled.
    Skips those already in the CRM.
    dry_run: leave unset to use the server policy (FULL_AUTO env: off = preview/safe,
    on = write automatically). Set dry_run=True to force a safe preview, dry_run=False to
    force a real write to the CRM.
    icos: target specific companies by IČO (e.g. ['17320429']) - use this to create exactly
    the companies you want; overrides the nace/region filters. Otherwise companies are picked
    by nace/region/exclude_debt/active_only filters.
    assignee_email: salesperson to assign the call to.
    """
    params = {"icos": icos, "nace": nace, "region": region, "exclude_debt": exclude_debt,
              "active_only": active_only, "limit": limit, "assignee_email": assignee_email}
    params = {k: v for k, v in params.items() if v is not None}
    body: dict = {"params": params}
    if dry_run is not None:          # otherwise the server's FULL_AUTO policy decides
        body["dry_run"] = dry_run
    return _post("/skills/create_contacts", body)


@mcp.tool()
def lead_detail(ico: str) -> dict:
    """
    Get one company's detail by registration number (ICO): enriched company row, recorded
    debts, and `persons` - the statutory representatives (konatelia/štatutári) to contact.
    """
    return _get(f"/leads/{ico}")


@mcp.tool()
def enrich_contact(ico: str, name: str | None = None, limit: int = 1,
                   reveal: str = "both", confirm: bool = False) -> dict:
    """
    Get contact details (email/phone via Lusha) for a company's statutory person(s), by IČO.
    CREDIT-SAFE: by default (confirm=false) it returns a QUOTE that ALREADY contains both
    `estimated_credits` (cost) and `credits_remaining` (balance) - use THOSE to tell the user the
    cost and what will be left. You do NOT need crm_status (that is only the Odoo connection) nor any
    separate balance call. Cached contacts are returned free. Set confirm=true to actually spend
    credits + reveal (cached forever after). Default reveals ONE person; `name` targets a specific
    person, `limit` (max 5) more. reveal: both | phones | emails. Cost: ~10 credits/phone, ~12 both.
    """
    q = f"?limit={int(limit)}&reveal={quote(reveal)}&confirm={'true' if confirm else 'false'}"
    if name:
        q += f"&name={quote(name)}"
    return _post(f"/leads/{quote(ico)}/enrich{q}", {})


@mcp.tool()
def lusha_credits() -> dict:
    """Lusha credit balance (total / used / remaining). Read-only, free - check before revealing."""
    return _get("/lusha/credits")


@mcp.tool()
def push_lead(ico: str, name: str | None = None, assignee_email: str | None = None,
             dry_run: bool | None = None) -> dict:
    """
    Push one company to the CRM (Odoo): create or reuse the company (dedup by IČO) + a
    person-contact (the statutory rep, with the CACHED phone/email - run enrich_contact first to
    populate it) + a 'Call' activity. dry_run unset = server policy (FULL_AUTO); True previews,
    False writes. `name` picks which statutory person to attach (default the primary).
    assignee_email = salesperson for the activity. Uses cached contact data only (no Lusha credits).
    """
    parts = []
    if name:
        parts.append(f"name={quote(name)}")
    if assignee_email:
        parts.append(f"assignee_email={quote(assignee_email)}")
    if dry_run is not None:
        parts.append(f"dry_run={'true' if dry_run else 'false'}")
    qs = ("?" + "&".join(parts)) if parts else ""
    return _post(f"/leads/{quote(ico)}/push{qs}", {})


@mcp.tool()
def ingest_jobs(query: str | None = None, days: int = 3) -> dict:
    """
    USER-TRIGGERED re-crawl: fetch job postings (profesia.sk) for `query` (a position/area like
    'python' or 'sales') from the last `days` days, store them AND match each to our company DB.
    TELL THE USER IT TAKES A MOMENT (~20-40s: it crawls several pages + pairs companies). Run this
    when the user wants a fresh search, then use find_hiring_companies. Returns fetched/stored/matched.
    """
    return _post("/jobs/ingest", {"query": query, "days": days})


@mcp.tool()
def find_hiring_companies(position: str | None = None, region: str | None = None,
                          only_matched: bool = False, limit: int = 20) -> dict:
    """
    Companies that are currently HIRING (from crawled job postings), joined with our company data
    (revenue, region, IČO). A hiring signal = an active, timely lead. only_matched=true returns
    only postings matched to a company in our DB (ready to enrich_contact + push_lead). Run
    ingest_jobs first if the postings may be stale.
    """
    q = f"?only_matched={'true' if only_matched else 'false'}&limit={int(limit)}"
    if position:
        q += f"&position={quote(position)}"
    if region:
        q += f"&region={quote(region)}"
    return _get(f"/jobs/search{q}")


@mcp.tool()
def push_hiring_lead(source: str, external_id: str, ico: str | None = None,
                     assignee_email: str | None = None, dry_run: bool | None = None) -> dict:
    """
    Push a hiring posting (from find_hiring_companies) to the CRM. Resolves the posting's company
    to our DB by name; on an ambiguous match it returns candidates - re-call with the chosen `ico`.
    Then creates company + statutory person-contact (cached phone) + Call activity. dry_run unset =
    server policy (FULL_AUTO); True previews. Pass source + external_id from a find_hiring_companies result.
    """
    qs = f"?source={quote(source)}&external_id={quote(external_id)}"
    if ico:
        qs += f"&ico={quote(ico)}"
    if assignee_email:
        qs += f"&assignee_email={quote(assignee_email)}"
    if dry_run is not None:
        qs += f"&dry_run={'true' if dry_run else 'false'}"
    return _post(f"/jobs/push{qs}", {})


@mcp.tool()
def database_status() -> dict:
    """
    Overview of the internal company database: total companies, how many are active, and how
    many have financial data (obrat/revenue, zisk/profit), VAT, or recorded debt. Use this to
    tell the user how much data is available before searching.
    """
    return _get("/status")


@mcp.tool()
def crm_status() -> dict:
    """
    Check whether the CRM (Odoo) connection works. Returns ok=true with the connected user when
    the connection and credentials are valid, or ok=false with an error otherwise. Use this to
    diagnose why creating contacts might fail. NOTE: this is the Odoo connection ONLY - it does NOT
    return Lusha credits; for the Lusha balance use lusha_credits (or the enrich_contact quote).
    """
    return _get("/odoo/ping")


@mcp.tool()
def list_crm_users(query: str | None = None) -> dict:
    """
    List CRM users / salespeople (name, login, email) you can assign a Call activity to (filter by
    name with `query`). Pick the right colleague, then pass their email as assignee_email to
    push_lead or schedule_call.
    """
    return _get(f"/crm/users?query={quote(query)}" if query else "/crm/users")


@mcp.tool()
def schedule_call(ico: str, assignee_email: str | None = None, days: int = 3,
                  force: bool = False, dry_run: bool | None = None) -> dict:
    """
    Schedule a Call activity on an EXISTING CRM contact (by IČO), ON DEMAND - not only at creation.
    Dedups: it will NOT create a duplicate open Call unless force=true. assignee_email = the
    salesperson (see list_crm_users). dry_run unset = server policy. The company must already be in
    the CRM (use push_lead first if not).
    """
    parts = [f"days={int(days)}", "kind=call", f"force={'true' if force else 'false'}"]
    if assignee_email:
        parts.append(f"assignee_email={quote(assignee_email)}")
    if dry_run is not None:
        parts.append(f"dry_run={'true' if dry_run else 'false'}")
    return _post(f"/leads/{quote(ico)}/activity?" + "&".join(parts), {})


@mcp.tool()
def list_filters() -> dict:
    """List every available filter key for find_companies (from the server's filter registry)."""
    return _get("/filters")


@mcp.tool()
def list_sectors() -> dict:
    """List known business sectors and the NACE codes each maps to (for the find_companies 'sector')."""
    return _get("/sectors")


@mcp.tool()
def nace_lookup(query: str, limit: int = 20) -> dict:
    """Search the official SK NACE codelist by name -> [{code, name}]. Resolve a specific activity to codes."""
    return _get(f"/nace/lookup?q={quote(query)}&limit={limit}")


if __name__ == "__main__":
    if MCP_TRANSPORT == "http":
        mcp.run(transport="streamable-http")  # serves the MCP endpoint at /mcp
    else:
        mcp.run()
