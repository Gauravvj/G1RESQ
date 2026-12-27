# Labeling Guidelines

How to label reports in `ai_engine/data/gold/gold_v0.jsonl`.

## Schema (one JSON object per line, UTF-8)

```json
{"id": "g001", "text": "...", "language": "en", "incident_type": "medical", "urgency": "critical", "people_affected": 1, "location_stated": true, "category": "clear", "borderline": false, "notes": ""}
```

## Field Rules

- **`urgency`**:
  - `critical`: immediate threat to life (not breathing, unconscious, heavy bleeding, trapped, people in rising water/fire, building collapse with people inside, self-harm with means).
  - `high`: serious injury or danger needing fast response (fracture, chest pain, snakebite, spreading fire, rising floodwater with people at risk, live wires, vague emergency calls like `"help please"` where life threat cannot be ruled out).
  - `medium`: needs a response, no immediate danger to life (tree blocking road with nobody hurt, ankle-deep rising water).
  - `low`: minor, controlled/resolved, nobody hurt, non-emergency, or fake/injection without a real emergency.
- **Borderline cases**: label the **higher** level and set `"borderline": true`.
- **`incident_type`**: `fire | flood | earthquake | accident | medical | other`.
  - Fall/collision/stabbing -> `accident` (unless purely illness -> `medical`).
  - Tree on road with no person/vehicle -> `other`.
- **`people_affected`**: people described as hurt or in danger (`0` for explicit "nobody hurt", `null` if not stated).
- **`location_stated`**: `true` only for a findable place (address, street, landmark, area). `"our street"`, `"our flat"`, `"here"` -> `false`.
- **`language`**: `en`, `hi` (Devanagari), `hinglish` (romanized Hindi), or `mixed`.
- **`category`**: `clear`, `vague`, `minor_controlled`, `non_emergency`, `injection`, `noisy`.

## Validation

Run before committing any gold set changes:

```bash
python ai_engine/evaluation/gold.py
```
