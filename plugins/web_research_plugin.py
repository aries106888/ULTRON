"""Plugin exposing multi-step web_research controller to Ultron's LLM (M8)."""
from __future__ import annotations

from webaccess.researcher import research

PLUGIN = {
    "name": "web_research",
    "description": (
        "Run bounded multi-step web research (search -> fetch multiple diverse sources -> cross-check -> cite) "
        "for comparisons, current events, prices, or multi-source verification."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "question": {"type": "STRING", "description": "Question or topic to research."},
            "depth": {"type": "STRING", "description": "'auto' (default), 'quick', or 'deep'."},
        },
        "required": ["question"],
    },
}


def run(parameters: dict, player=None, session_memory=None) -> str:
    p = parameters or {}
    q = (p.get("question") or "").strip()
    if not q:
        return "Please provide a research question."

    if player and hasattr(player, "set_active_task"):
        player.set_active_task("web_research", label="RESEARCHING LIVE WEB", details=q[:60])

    out = research(q, depth=p.get("depth") or "auto")
    if not out.get("ok"):
        errs = "; ".join(out.get("errors") or [])
        return f"I couldn't find reliable data on that. Errors: {errs}"

    if player and hasattr(player, "show_content"):
        player.show_content("WEB SOURCES", out.get("citations_panel", ""))

    blocks = []
    for f in out.get("fetches", []):
        if f.ok:
            blocks.append(f.safe_prompt_block or f.content_text)
        if f.injection_flags and player and hasattr(player, "write_log"):
            player.write_log(f"ERR: Security warning — prompt-injection pattern flagged in {f.final_url}: {f.injection_flags}")

    if not blocks:
        # Fall back to search snippets if pages couldn't be fetched
        for sr in out.get("searches", []):
            for r in sr.results:
                blocks.append(f"[{r.rank}] {r.title} ({r.domain}) — {r.snippet}\nURL: {r.url}")

    return (
        f"Research date: {out['date']}\n"
        f"Note any conflicting claims between sources and cite URLs + fetched_at dates.\n\n"
        + "\n\n".join(blocks)
        + "\n\n"
        + out.get("citations_panel", "")
    )
