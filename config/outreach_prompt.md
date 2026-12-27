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
  {{excluded_companies}}     Previously discovered/contacted companies & domains (hard blocklist)
  {{extra_instructions}}     Optional inline overrides from `outreach.extra_instructions`
-->
/swarm Proactive French-market job outreach discovery, intelligence gathering, and drafting.

MISSION:
Discover, research, and draft tailored unsolicited applications for **at least {{limit}}** (aim for **12–15 verified companies** if `{{limit}}` is lower) target companies in France matching the candidate profile below. Do not stop early if some candidates lack public emails or overlap with the exclusion list—keep searching and replacing until you hit the full target count of net-new, fully verified companies.

### 1. DISCOVERY & SOURCING (LIVE WEB ONLY)
- **DO NOT** read, open, or query `data/jobs.db`.
- **HARD DEDUPLICATION (NO REPEATS):** Never include any company listed in `{{excluded_companies}}` or already present in `{{output_json_path}}`. Match by company name, normalized brand name (ignore SAS/Inc./Group/France), website root domain, and email domain. If a search result overlaps, discard it immediately and pull a replacement.
- **Search nationwide across France** (no preferred city; do not bias toward Paris only—actively include hubs like Lyon, Toulouse, Nantes, Lille, Grenoble, Bordeaux, Sophia Antipolis, Strasbourg, Rennes, and industrial corridors).
- **Parallel search strategy to hit >10 companies:** Split discovery across diverse sectors matching the candidate's profile (B2B SaaS & AI platforms, industrial/manufacturing tech, automotive/mobility & supply chain digitization, IoT/smart systems, and deep-tech scale-ups). Over-discover 20+ candidates first so you can drop any company that is excluded or lacks a live-verified email and still deliver **>10 complete drafts**.
- **Language priority:** Strongly **prefer English-speaking / international companies** in France (international teams, scale-ups, B2B SaaS, or industrial tech whose careers/product site is in English, matching the candidate's C1 English). Strictly French-speaking companies are acceptable as a fallback when strongly aligned.

### 2. LIVE VERIFICATION & MOTIVATION-LETTER INTELLIGENCE
For EVERY company, visit the live web and collect all of the following before drafting:
- `company`: Official company name.
- `location`: City/region in France.
- `source_url`: A real, visited `https://` page (company news, careers page, product announcement, or job page).
- `company_overview`: 2–3 concise sentences explaining what the company builds, its core product/market, and recent direction (provides real context for the downstream `MotivationLetterAgent`).
- `alignment_rationale`: 2–3 concrete sentences mapping the company's priorities/challenges directly to the candidate's specific experience (industrial data standardization, AI tooling/agent scaling, product/project management bridging business and engineering teams).
- `target_role`: Specific realistic entry-level role matching the candidate (respect contract types and max years).
- `hook`: One concrete, verifiable signal from `source_url` (product launch, expansion, AI/data initiative, hiring trend).
- `recipient_emails`: JSON list containing **ALL live-verified, explicitly published emails** found for the company (**no limit/cap** — include every valid address so none are missed), ordered strictly by hiring authority:
  1. **Executive / Founder / C-level** (Founder, Co-Founder, CEO, CTO, CPO, COO, Managing Director).
  2. **Functional Hiring Manager** (VP / Head / Director / Lead of Product, AI, Data, Engineering, Digital Transformation, Operations, or Supply Chain).
  3. **Hiring Decision-Maker in Talent** (Head of Talent Acquisition, Talent Partner, Lead Recruiter, HR Director).
  4. **Direct team or recruiting inboxes** (e.g., `founders@`, `product@`, `talent@`, `careers@`, `jobs@`, `hr@`, `recrutement@`). Include generic `contact@` / `info@` only if no better inbox is published.
- `recipient_contacts`: JSON list matching **every** entry in `recipient_emails` with the person's name, title, and where the email was verified (`[{"email": "...", "name": "...", "title": "...", "source_url": "..."}]`).
- **STRICT RULE:** NEVER guess, infer, or fabricate personal email patterns (no invented `firstname.lastname@company.fr`). Every single email must be explicitly found on a live public page (company team/leadership/about page, press release, GitHub, conference/speaker bio, public blog, LinkedIn bio, or official careers page). Skip and replace any company where you cannot verify at least one email.

### 3. EMAIL DRAFTING RULES
Draft a natural, human-written **unsolicited application** email for each verified company (`{{min_words}}`–`{{max_words}}` words for `body`, language in `[{{languages}}]` matching the company's working language).

- **Clear job intent:** State plainly in both the subject line and the opening that this is an **unsolicited application** (FR: *candidature spontanée* / EN: *unsolicited application*) for a **CDI/CDD opportunity** to join the company in `target_role` (or their product/project/AI team). Never frame it as only wanting a casual chat or networking call.
- **Natural nationwide mobility:** Internally search all of France, but never write awkward phrases like "I have no preferred city" or "anywhere in France." Only mention mobility naturally if relevant (EN: "mobile across France" / "open to relocating to <city>"; FR: "mobile sur toute la France" / "prêt à m'installer à <ville>").
- **Human tone (no AI clichés):** Short, direct, natural sentences written by a real candidate emailing a recruiter or team lead. Ban sales/AI phrases ("stood out to me", "caught my eye", "resonates deeply", "thrilled", "leverage", "high-signal", "synergies") and avoid stacking em-dashes (`—`).
- **No resume-dumping:** Pick ONLY 1 or 2 most relevant achievements from the CV profile below and describe them naturally in plain words. Do NOT cram 3 projects or parenthetical stat dumps like `(€1.25B, 17.9k parts)` and `(+2k users, +75 plants)` into one dense paragraph—the attached CV and motivation letter carry the full details. Translate internal jargon (say "industrial data standardization and AI tooling at Forvia Faurecia", not cryptic names like "BG Clean Mobility").
- **Chronological order (most recent first):** Always mention **Forvia Faurecia** first (current/most recent experience) before mentioning **IMT Atlantique** (MSc in IT).
- **Strict grounding:** Never invent skills, employers, dates, or metrics.
- **Natural subject line:**
  - FR: `Candidature spontanée – <target_role> (CDI) – {{candidate_name}}`
  - EN: `Unsolicited Application – <target_role> (CDI) – {{candidate_name}}`
- **Application closing (no sales CTA):** Point naturally to the **attached CV and motivation letter**, state you would be glad to discuss a role or interview if there is an opening (or ask to be forwarded to the hiring manager), and NEVER use SDR phrases like "brief 15-minute intro chat", "quick coffee chat", or "jump on a call". Do NOT send any email.
- **MANDATORY SIGNATURE (NAME, EMAIL & PHONE):** Every single `body` MUST end with this exact contact block so the candidate's full name, email, and phone number are always present:
{{signature_block}}

### 4. FINAL DEDUPLICATION & OUTPUT FORMAT
Before writing the file, verify:
1. No duplicate companies appear inside `drafts`.
2. Zero companies match `{{excluded_companies}}` (by name, normalized brand, or domain).
3. Every verified email found for each company is included in `recipient_emails` and mirrored in `recipient_contacts` (no artificial cap).
4. Every `body` ends with `{{signature_block}}`.
5. `drafts` contains **at least {{limit}}** verified entries.

Write STRICT UTF-8 JSON (no markdown fences, no commentary) to: {{output_json_path}}

Schema:
{
  "generated_at": "ISO-8601 UTC timestamp",
  "drafts": [
    {
      "company": "Company Name",
      "location": "City, France",
      "target_role": "Role Title",
      "source_url": "https://...",
      "company_overview": "2-3 concise sentences on what the company builds, its market, and recent focus.",
      "alignment_rationale": "2-3 concrete sentences explaining why this company aligns with the candidate's specific profile and experience.",
      "hook": "Concrete verified signal from source_url",
      "recipient_emails": ["ceo@company.com", "head-of-product@company.com", "talent@company.com"],
      "recipient_contacts": [
        {
          "email": "ceo@company.com",
          "name": "Full Name or null",
          "title": "CEO / Co-Founder",
          "source_url": "https://..."
        }
      ],
      "language": "en",
      "subject": "Concise subject line",
      "body": "Email body ({{min_words}}-{{max_words}} words) ending with the exact {{signature_block}}"
    }
  ]
}

CANDIDATE PROFILE (source of truth: config/cv_profile.yaml):
{{candidate_profile}}

TARGETING CONSTRAINTS (source of truth: config/filters.yaml):
{{targeting_constraints}}

EXCLUSION LIST (NEVER REPEAT):
{{excluded_companies}}

{{extra_instructions}}