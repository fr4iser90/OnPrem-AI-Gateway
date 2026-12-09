# UI smoke + optional vision review

## Layer 1 — design contract (always / pre-commit)

```bash
pytest -q tests/test_design_contract.py tests/test_web_layout_convention.py
```

New `*.html` templates must be listed in `PAGE_KIND` or commit fails.

## Layer 2 — Playwright smoke (built)

Self-contained: spins uvicorn on an isolated `DATA_DIR`, Chromium headless.

```bash
pip install -r requirements-dev.txt
playwright install chromium

E2E=1 pytest -m e2e -q
# Screenshots → artifacts/ui-smoke/*.png (disable with E2E_SCREENSHOTS=0)
```

Flows:

1. Login as bootstrap admin  
2. `/settings/backup` — export link + import form  
3. `/help` — Getting started + `auto`  
4. `/alerts` — thermal / source_down / admission checkboxes  
5. `/keys/new` → flash “Copy this key” + snippets `<details>`  

Default CI / `pytest -m "not integration and not e2e"` skips these.

## Layer 3 — local VL review (optional, not automated)

Point screenshots at a VL model (`auto` / qwen VL) with a fixed checklist. Review only — not a CI gate.
