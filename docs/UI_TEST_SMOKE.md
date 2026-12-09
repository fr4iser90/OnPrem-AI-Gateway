# UI smoke + optional vision review (sketch)

Linked from ROADMAP / CHANGELOG discussion. User asked to sketch UI testing and
why design contract missed new templates until commit.

Goal: catch broken pages **before** prod, without claiming “UX is good” from CI alone.

## Why design contract missed `backup.html` / `help.html` in the agent session

Pre-commit runs `pytest tests/test_design_contract.py` when templates are staged.
That test **requires every `*.html` in `PAGE_KIND`**. New pages must be classified
(`browse` / `task` / …) or commit fails.

During 0.3 implementation we ran unit tests (`test_backup_export`, `test_fleet_follow`, …)
but **not** the design contract. The hook only fires on commit — so the gap showed up
when you committed, which is working as designed. Lesson: after adding templates, run:

```bash
pytest -q tests/test_design_contract.py tests/test_web_layout_convention.py
```

## Layer 1 — already in repo

| Check | What it catches |
|-------|-----------------|
| `test_design_contract.py` | Unclassified templates, Pulse drift, old LocalAI chrome |
| `test_web_layout_convention.py` | Eyebrows, form narrowing, etc. |

## Layer 2 — Playwright smoke (proposed, not built yet)

Minimal flows against local `http://localhost:9080` (or compose):

1. Login as admin  
2. `/settings/backup` — Export button + Import form visible  
3. `/help` — Base URL + `auto` copy visible  
4. `/keys/new` → create → flash shows key + snippet `<details>`  
5. `/alerts` — new checkboxes present  

Optional: screenshot each step into `artifacts/ui-smoke/`.

Stack: `playwright` + pytest marker `e2e` (skip in default CI unless `E2E=1`).

## Layer 3 — local VL review (optional)

Not a CI gate. After smoke screenshots:

1. Point client at your gateway VL model (`auto` / qwen VL)  
2. Send 3–5 screenshots + fixed checklist prompt, e.g.  
   - Missing labels?  
   - Too much text above the fold?  
   - Primary action unclear?  
   - Contrast / mono overflow?  

Use as a second opinion before tagging a release — still do a 5‑minute human click with one friend.

## Suggested order

1. Keep classifying every new template in `PAGE_KIND` (done for backup/help)  
2. Add Playwright smoke when you next touch UI heavily  
3. Wire VL review script only if you already screenshot in smoke  
