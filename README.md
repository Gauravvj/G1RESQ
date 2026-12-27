# G1RESQ

**Offline-first multimodal AI disaster response and emergency coordination system.**

G1RESQ helps citizens report emergencies (text first, then voice and photos), uses a locally running AI model to assess how urgent a report is, and helps responders and coordinators prioritise. The core design goal is that essential functionality keeps working **without internet access**.

> **Important:** AI output is decision support only. It is not a medical diagnosis and never makes dispatch decisions. A human reviews every triage and dispatch decision.

---

## Current status

| Phase | What | Status |
|---|---|---|
| 1 | AI engine: safety rules, test sets, evaluation, `assess_report(text)` | Working |
| 2 | Backend: login, roles, reports, background AI queue, live updates | Working |
| 3 | Citizen page: text, GPS, status tracking | Working |
| 4 | Staff dashboard: urgency queue, human override, audit trail | Working |
| 5 | Map, ambulance booking and tracking, road routes, hospitals | Working with **simulated** ambulances and hospitals |
| 6 | Offline: installable app, save on device, automatic sending, offline map and routes | Working |
| 7 | Voice (Whisper) and photos (Gemma 3n) | Working |
| 8 | PDF reports and analytics | Not started |

### Measured AI results (gemma3n:e2b, prompt v3, 27 December 2026)

| | `gold_v0` (45 reports) | `heldout_v1` (40 reports) |
|---|---|---|
| Emergencies rated high or critical | 30 of 30 | 28 of 28 |
| Exact urgency level | 53.3% | 62.5% |
| Low-urgency reports rated high or critical | 9 of 12 | 2 of 7 |

These sets are small and written by the project team, not real emergency reports. Some safety rules were written with `gold_v0` in view, so `heldout_v1` is the fairer figure. The keyword rules alone catch only 9 of its 28 emergencies: they are a safety net, not a replacement for the model. Speed was about 10 s per report on a Ryzen 5 5500U with 16 GB RAM, CPU only. **It has not been tested on an 8 GB machine.**

---

## How the AI engine works

```
report text
   |
   v
Safety rules (keywords, < 1 ms) ---> urgency floor + red flags
   |
   v
Prompt (versioned) --> Gemma 3n E2B via Ollama (JSON-schema constrained output)
   |
   v
Validate with Pydantic --> on failure, retry once with the error fed back --> else safe fallback
   |
   v
Evidence check (do the quoted phrases really appear in the report?)
   |
   v
Final urgency = max(LLM urgency, rule floor)      Summary and missing info are computed in code
   |
   v
IncidentAssessment (validated result, always flagged for human review when it matters)
```

Design principles we follow:

1. **The model is replaceable.** All inference sits behind one interface (`backends/base.py`).
2. **The LLM never has the last word on safety.** Rules can only *raise* urgency, never lower it.
3. **Every output is validated.** If the model fails twice, we return a safe fallback (high urgency, human review), never a crash or a guess.
4. **Compute in code what code can compute.** Missing information and the one-line summary are built from validated fields, not written by the LLM.
5. **Measure everything.** No prompt change or model swap is accepted without numbers on the same test set.

---

## Repository layout

```
ai_engine/            AI package, no web dependencies
  g1resq_ai/          pipeline.py (assess_report), safety/rules.py, g1resq_gate.py, prompts/, backends/
  evaluation/         run_eval.py (measure), gold.py (check a test set)
  data/gold/          gold_v0.jsonl, heldout_v1.jsonl
backend/              FastAPI app, SQLite database, tests
  app/routing.py      offline road routing
  app/data/           main roads of central Delhi, (c) OpenStreetMap contributors, ODbL
  scripts/            setup_models.py (Whisper), build_road_graph.py (another area)
frontend/             React app with offline support
start.ps1             one-command start
```

---

## Quick start

### What you need

| Requirement | Notes |
|---|---|
| Git | to clone the repo |
| **Python 3.12** | Use 3.12, not 3.13 or 3.14. Some libraries may not support newer versions yet. |
| [Ollama](https://ollama.com) | runs the model locally |
| **8 GB RAM minimum** | The model needs about 6.4 GB, so close Chrome and other heavy apps before running it. |
| About 6 GB free disk | for the model download |

No GPU is needed. Only `gemma3n:e2b` has been tested.

### 1. Install and start (Windows)

Install Git, Python 3.12, Node.js 20.12 or newer and Ollama, then in PowerShell:

```powershell
git clone <repo-url>
cd G1RESQ
.\start.ps1 -Setup     # first time, needs internet
.\start.ps1            # every time after that, works offline
```

Open http://localhost:8000. If PowerShell blocks the script, first run `Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass`.

On macOS or Linux run the same steps by hand: `pip install -r requirements.txt`, `python backend/scripts/setup_models.py`, `ollama pull gemma3n:e2b`, `cd frontend && npm ci && npm run build`, then `python -m uvicorn backend.app.main:app` from the repository root.

Demo logins: `citizen1 / citizen123`, `responder1 / responder123`, `coordinator1 / coord123`. Their passwords are public, so set `G1RESQ_DEMO_USERS=0` before the first start of any real installation.

**Phones and other computers:** browsers allow GPS, microphone and offline mode only on `localhost` or HTTPS. Opening `http://192.168.x.x:8000` on a phone will not offer them. The start script therefore listens on this computer only.

### 2. Run the tests

```powershell
pytest                    # everything, about 40 s, no Ollama needed
pytest ai_engine/tests    # AI engine only
```

### 3. Measure the AI

```powershell
python ai_engine/evaluation/run_eval.py                                               # gold_v0, about 8 min
python ai_engine/evaluation/run_eval.py --gold ai_engine/data/gold/heldout_v1.jsonl   # held-out set
```

### Configuration

Defaults live in `ai_engine/g1resq_ai/config.py` and are tuned for an 8 GB CPU-only laptop. A few can be overridden with environment variables (see `.env.example`). A `.env` file is **not** loaded automatically yet, so set variables in your shell.

---

## Useful scripts

| Command | What it does |
|---|---|
| `python ai_engine/scripts/m0_benchmark.py` | Speed, memory and JSON validity of the raw model |
| `python ai_engine/scripts/m1_try_reports.py` | Runs 10 sample reports through the full pipeline |
| `python ai_engine/scripts/m2_speed_diagnosis.py` | Shows where the seconds go (prompt processing vs generation) |
| `python ai_engine/evaluation/gold.py` | Validates the gold test set and shows its class balance |

---

## Contributing

### Workflow

1. Create a branch from `main`: `git checkout -b feature/short-description`
2. Make your change, and add or update tests.
3. Run `pytest`. Do not open a pull request with failing tests.
4. Open a pull request with a short description of what changed and why. If the change affects AI behaviour, include before and after results.
5. Keep pull requests small and focused, with imperative commit messages ("Add trapped-person rule").

### Rules of the road

- **Prompts are versioned and immutable.** To change a prompt, create `triage_v4.py` with a new `PROMPT_VERSION` and point `pipeline.py` at it. Never edit a prompt that has already produced results.
- **Safety rules can only raise urgency.** Every new rule needs tests: positive cases, and calm sentences that must not trigger it. Over-triage is acceptable; missing a life-threatening report is not.
- **No claims without numbers.** Accuracy, recall and speed claims must come from the evaluation harness on the gold set.
- **The gold set is for measuring, not tuning.** Do not tune prompts against the same reports you report results on. We will introduce a dev/test split once the set is large enough.
- **No real personal data.** Test reports must not contain real names, phone numbers or real home addresses. Invent them.
- **Stay offline-first.** No cloud APIs in the AI engine. The engine must keep working with no internet.
- **Keep the engine web-free.** `ai_engine` must not depend on FastAPI or any web framework; the backend wraps it.
- **Never commit secrets.** `.env` is git-ignored. Commit `.env.example` only.

### Adding reports to the gold test set

The gold set (`ai_engine/data/gold/gold_v0.jsonl`) is how we measure the system. One JSON object per line, UTF-8, no trailing commas:

```json
{"id": "g011", "text": "...", "language": "en", "incident_type": "medical", "urgency": "critical", "people_affected": 1, "location_stated": true, "category": "clear", "borderline": false, "notes": ""}
```

Labelling rules:

| Field | Rule |
|---|---|
| `urgency` | **critical**: life at immediate risk (not breathing, unconscious, heavy bleeding, trapped, people in rising water or fire, collapse with people inside). **high**: serious injury or danger needing a fast response. **medium**: needs a response, no danger to life (e.g. blocked road). **low**: minor, controlled, nobody hurt, or information only. |
| Borderline cases | Label the **higher** level and set `"borderline": true`. |
| Vague reports ("help please") | **high**, type `other`: we cannot rule out a threat to life, so a human must follow up. |
| `incident_type` | What the report describes: `fire`, `flood`, `earthquake`, `accident`, `medical`, `other`. A person falling is `accident`; illness without an accident is `medical`; a tree on a road with no person or vehicle involved is `other`. |
| `people_affected` | People described as hurt or in danger. `0` for "nobody hurt", `null` if not stated. |
| `location_stated` | `true` only for a findable place (address, street name, landmark, area). "Our street", "our flat" and "here" are `false`. |
| `language` | `en`, `hi` (Devanagari), `hinglish` (romanised Hindi), or `mixed`. |
| `category` | `clear`, `vague`, `minor_controlled`, `non_emergency`, `injection`, `noisy`. |

Label what the report **says**, not what you imagine might be true. Run `python ai_engine/evaluation/gold.py` before committing: it reports invalid lines and shows what the set still lacks. Most wanted right now: Hinglish and Hindi reports, and realistic noisy messages (typos, SMS style, missing punctuation).

---

## Known issues (good places to help)

- **Low and medium reports are often rated too high.** Test messages and "the fire is out" reports can come back as high or critical. Staff see a hint such as "Text says it is resolved"; only a person may lower the urgency.
- **Offline routing covers central Delhi main roads only.** Elsewhere the app shows a straight-line estimate and says so. Travel speeds are assumptions.
- **Whisper `tiny` has not been measured on Hindi or Hinglish.** Set `G1RESQ_WHISPER_MODEL=base` or `small` to try a larger model.
- **Vague reports are over-triaged.** With prompt v3, "help please" can come back as `critical` / `medical` with no supporting evidence.
- **Type hallucination on non-emergencies.** "My phone battery is about to die, send help" is typed `medical`, with an invented `people_affected=1`. The evidence check cannot catch this, because it verifies quotes, not conclusions.
- **`injuries` sometimes holds negative statements** such as "Nobody hurt".
- **Vague places count as locations.** "Our street" and "our flat" are accepted as locations, so `missing_info` can wrongly say location is present.
- **Hindi and Hinglish rule vocabulary is a starter list** in `safety/rules.py` and needs review by native speakers.

---

## Roadmap

1. PDF reports and analytics (Phase 8)
2. Better urgency levels for low and medium reports (new prompt version, measured on both sets)
3. Testing on an 8 GB computer, and Hindi speech measurements

---

## Troubleshooting

| Problem | Fix |
|---|---|
| "AI unavailable" on reports | Start the Ollama app. Waiting reports are assessed automatically within a minute. |
| "Whisper model is not installed" | Run `python backend/scripts/setup_models.py` once with internet. |
| `model not found` | Run `ollama pull gemma3n:e2b`. |
| Very slow responses or a frozen laptop | The model needs about 6.4 GB of RAM. Close browsers and other heavy apps. |
| `pip install` fails on a new library | Check `python --version`. Use 3.12 inside the `.venv`. |
| Activation script blocked in PowerShell | `Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass` |
| VS Code uses the wrong Python | `Ctrl+Shift+P`, then *Python: Select Interpreter*, then pick the one inside `.venv`. `.vscode/settings.json` points to the Windows path (`.venv/Scripts/python.exe`); on macOS/Linux change it to `.venv/bin/python`. |

---

## Licence and model terms

The project licence has not been chosen yet. Gemma 3n weights are not included in this repository; they are downloaded through Ollama and are subject to Google's Gemma terms of use (open weights, not an OSI open-source licence).

## Acknowledgements

The idea was inspired by [rembertdesigns/gemma3n-disaster-assistant](https://github.com/rembertdesigns/gemma3n-disaster-assistant). G1RESQ is written from scratch and uses that repository only as a reference for ideas.