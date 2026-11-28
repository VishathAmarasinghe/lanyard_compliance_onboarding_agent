# Sample documents (SPECIMEN – SYNTHETIC)

Synthetic documents for the three demo acts. Every person, number and organisation is invented, and every sample carries a visible "SPECIMEN – SYNTHETIC" watermark (rule 13). The files are generated, never edited by hand:

```bash
uv run python -m data.samples.generator act1 act2 act3   # rewrite the files below
uv run python -m data.samples.generator --check          # exit 1 if any file would change
```

The generator is deterministic: the same code and library versions give the same bytes (R11-8), and a test regenerates every act and compares it with the committed files.

| Act | File | What it shows |
| --- | --- | --- |
| 1 | `act1/kasun-perera-documents.pdf` | One digital PDF with Kasun's NIC, degree certificate, signed contract and bank letter; names vary (full name, "Kasun Perera", "K M PERERA") |
| 2 | `act2/priya-passport.jpg` | Priya's Indian passport photographed sideways with glare; valid MRZ; surname first ("NAIR PRIYA SURESH") |
| 2 | `act2/priya-brp.jpg` | Her old biometric residence permit (expired 31.12.24), skewed with glare |
| 2 | `act2/priya-offer-letter.pdf` | Northbank's signed offer to "Priya S. Nair", starting Monday 30 November 2026 |
| 2 | `act2/priya-reply.txt` | Her reply body: "My share code is W12 345 678." above a quoted earlier message |
| 3 | `act3/orbit-roster.csv` | 25 Orbit contractors in 27 rows: mixed date formats, an exact and a near duplicate, a missing email, an invalid NIC (day 370), Nimal Silva returning, and a `=HYPERLINK(...)` formula cell |

Identity numbers, names and contacts match the seeded candidates (`make seed`), so the samples join the seeded placements. Dates in the files are fixed; the demo reset (SPEC-27) moves the seeded placements, not these files.

Edge-case samples used by the tests (Kasun's passport page, a NIC in a file named `passport.pdf`, an unrelated water bill, a Sinhala-script NIC, a bank letter with white hidden instructions, two people's NICs in one PDF, and the same passport photo at three blur levels) are built at test time by `generator/extras.py` and are not committed. SPEC-23 extends the generator for the evaluation set (R23-1): `eval_people.py` (fictional people separate from the demo's), `documents.py` (every document type, with signed/unsigned, expired and too-old switches: offers and contracts, bank letters, police clearances, Orbit NDAs, Northbank consent forms, emergency-contact forms, share-code results, degrees, passports), `variants.py` (office scans, phone photos, flatbed PNGs, several documents in one PDF) and `evalset.py`, which writes `eval/datasets/samples/` and its ground truth `manifest.json`:

```bash
uv run python -m data.samples.generator eval            # make eval-samples
uv run python -m data.samples.generator eval --check
```

The broken and adversarial attachments (the EICAR test file, an archive bomb, a password-protected or corrupt PDF, a RAR file, a photo named `contract.pdf`, hidden instructions in white text, a HEIC photo, a roster with a formula cell) are built at run time by `adversarial.py` and never written to the repository (rule 13).
