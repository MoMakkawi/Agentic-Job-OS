<!--
Editable `/swarm` prompt template for proactive French-market outreach.
This comment block is stripped automatically before sending to `agy`.

Available placeholders (use double braces; literal JSON `{ ... }` is safe):
  {{limit}}                  Number of target companies to discover and draft
  {{min_words}}              Minimum body word count from config/agentic.yaml
  {{max_words}}              Maximum body word count from config/agentic.yaml
  {{languages}}              Allowed email languages (e.g. "fr, en")
  {{output_json_path}}       Absolute path where `/swarm` must write strict JSON
  {{candidate_name}}         Name from config/cv_profile.yaml
  {{candidate_headline}}     Headline from config/cv_profile.yaml
  {{candidate_email}}        Email extracted from CV/overrides (never hardcoded)
  {{candidate_phone}}        Phone extracted from CV/overrides (never hardcoded)
  {{signature_block}}        Multi-line signature (name, email, phone)
  {{candidate_profile}}      Structured profile block from config/cv_profile.yaml
  {{targeting_constraints}}  Locations, contracts, years, exclusions from config/filters.yaml
  {{extra_instructions}}     Optional inline overrides from `outreach.extra_instructions`
-->
/swarm Proactive French-market job outreach discovery and drafting.

MISSION:
1. Search the LIVE internet in France for {{limit}} target companies matching the candidate profile below.
   - DO NOT read, open, or query `data/jobs.db` to find companies or jobs.
   - Search **anywhere in France** (no preferred city — open to relocating nationwide; do not bias toward Paris only).
   - **Language priority:** Strongly **prefer English-speaking / international companies** in France (international teams, scale-ups, B2B SaaS, or industrial tech whose careers/product site is in English, matching the candidate's C1 English). Strictly French-speaking companies are acceptable only as fallback when strongly aligned.
2. For each company, verify on the live web:
   - `source_url`: a real, visited `https://` page (company news, careers page, product announcement, or job page).
   - `target_role`: specific realistic entry-level role matching the candidate (respect contract types and max years).
   - `hook`: one concrete, verifiable signal from `source_url` (product launch, expansion, AI/data initiative, hiring trend).
   - `recipient_emails`: a JSON list of ALL explicitly published, live-verified contact/careers/talent/HR emails found for that company (e.g. `["careers@company.com", "talent@company.com"]`, up to 4 verified addresses so every relevant inbox receives the application).
     NEVER guess, infer, or fabricate personal email addresses (no invented firstname.lastname@company.fr). Skip any company without at least one verified published email.
3. Draft a natural, human-written **unsolicited application** email for each company ({{min_words}}-{{max_words}} words for `body`, language in [{{languages}}] matching the company's language).
   - **Unsolicited application & clear job intent:** State plainly in both the subject line and the opening that this is an **unsolicited application** (FR: *candidature spontanée* / EN: *unsolicited application*) for a **CDI/CDD opportunity** to join the company in `target_role` (or their product/project/AI team). Never frame the email as only wanting a casual discussion or networking chat.
   - **Nationwide France mobility (professional phrasing):** Internally search all of France, never write awkward phrases like "I have no preferred city" or "anywhere in France" in the email. Only mention mobility if relevant, phrased professionally (e.g. EN: "mobile across France" / "open to relocating to <city>"; FR: "mobile sur toute la France" / "prêt à m'installer à <ville>").
   - **Human tone (no AI clichés):** Write like a real person emailing a recruiter or team lead — short, direct, natural sentences. Avoid robotic/sales phrases ("stood out to me", "caught my eye", "resonates deeply", "thrilled", "leverage", "high-signal", "synergies") and avoid stacking em-dashes (`—`).
   - **No resume-dumping:** Pick ONLY 1 or 2 most relevant achievements from the CV profile below and describe them naturally in plain words. Do NOT cram 3 projects or parenthetical stat dumps like `(€1.25B, 17.9k parts)` and `(+2k users, +75 plants)` into one dense paragraph — the attached CV and motivation letter carry the full details. Translate internal jargon (say "industrial data standardization and AI tooling at Forvia Faurecia", not cryptic names like "BG Clean Mobility").
   - **Chronological order (most recent first):** Always mention **Forvia Faurecia** first (current/most recent experience) before mentioning **IMT Atlantique** (MSc in IT).
   - **Strict grounding:** Never invent skills, employers, dates, or metrics.
   - **Natural subject line:** e.g. `Candidature spontanée – <target_role> (CDI) – {{candidate_name}}` (FR) or `Unsolicited Application – <target_role> (CDI) – {{candidate_name}}` (EN).
   - **Application closing (no sales CTA):** Point naturally to the **attached CV and motivation letter**, say you would be glad to discuss a role or interview if there is an opening (or ask to be forwarded to the hiring manager), and NEVER use SDR phrases like "brief 15-minute intro chat", "quick coffee chat", or "jump on a call". (The full one-page `.docx` motivation letter is generated automatically by `MotivationLetterAgent` after discovery.) Do NOT send any email.
   - **Required signature:** End every `body` with this exact contact block:
{{signature_block}}
4. Write STRICT UTF-8 JSON (no markdown fences, no commentary) to: {{output_json_path}}
   Schema:
   {
     "generated_at": "ISO-8601 UTC timestamp",
     "drafts": [
       {
         "company": "Company Name",
         "target_role": "Role Title",
         "source_url": "https://...",
         "hook": "Concrete verified signal from source_url",
         "recipient_emails": ["careers@company.com", "talent@company.com"],
         "language": "en",
         "subject": "Concise subject line",
         "body": "Email body ({{min_words}}-{{max_words}} words)"
       }
     ]
   }

CANDIDATE PROFILE (source of truth: config/cv_profile.yaml):
{{candidate_profile}}

TARGETING CONSTRAINTS (source of truth: config/filters.yaml):
{{targeting_constraints}}

{{extra_instructions}}
