"""Bilingual (EN/FR) skill & tool lexicon and must-have vs nice-to-have extraction."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Optional

from layers.scoring.profile import CandidateProfile
from shared.text import dedupe_keep_order, is_optional, norm, segments

# (canonical display name, list of accent-folded lowercase aliases/patterns)
SKILL_LEXICON: tuple[tuple[str, tuple[str, ...]], ...] = (
    # Product & Agile
    ("Product Management", ("product management", "gestion de produit", "product manager", "chef de produit")),
    ("Product Discovery", ("product discovery", "discovery", "user research", "recherche utilisateur", "interviews utilisateurs")),
    ("Product Roadmap", ("roadmap", "feuille de route", "product roadmap")),
    ("User Stories", ("user story", "user stories", "backlog", "product backlog", "epics")),
    ("A/B Testing", ("a/b testing", "a/b test", "ab testing", "experimentation")),
    ("PRD / Specs", ("prd", "specifications fonctionnelles", "cahier des charges", "functional specs", "functional specifications")),
    ("UX / UI", ("ux/ui", "ui/ux", "ux design", "ui design", "wireframe", "wireframes", "prototypage", "prototyping", "design thinking", "parcours utilisateur")),
    ("Agile", ("agile", "agilite")),
    ("Scrum", ("scrum", "sprint", "ceremonies agiles")),
    ("Kanban", ("kanban",)),
    ("SAFe", ("safe",)),
    ("Go-to-Market", ("go-to-market", "go to market", "gtm")),
    ("Pricing / Monetization", ("pricing", "monetization", "monetisation")),
    ("KPIs / OKRs", ("kpi", "kpis", "okr", "okrs", "north star", "indicateurs de performance")),
    # Project, Program & Delivery
    ("Project Management", ("project management", "gestion de projet", "pilotage de projet", "chef de projet")),
    ("Program Management", ("program management", "gestion de programme", "multi-projets")),
    ("PMO", ("pmo", "gouvernance projet", "comite de pilotage", "copil")),
    ("Risk Management", ("risk management", "gestion des risques", "mitigation")),
    ("Budget Management", ("budget", "suivi budgetaire", "p&l", "cost control", "maitrise des couts")),
    ("Planning / Scheduling", ("planning", "gantt", "ms project", "jalons", "milestones")),
    ("Stakeholder Management", ("stakeholder", "stakeholders", "parties prenantes", "comex", "codir", "c-level")),
    ("Vendor Management", ("vendor management", "gestion des fournisseurs", "gestion des prestataires", "appel d'offres", "rfp", "rfi")),
    ("Delivery Management", ("delivery management", "service delivery", "release management", "mep", "mise en production")),
    ("ITIL", ("itil", "sla", "incident management")),
    # Business Analysis, AMOA & Consulting
    ("AMOA / MOA", ("amoa", "moa", "maitrise d'ouvrage", "assistance a maitrise d'ouvrage")),
    ("Business Analysis", ("business analysis", "business analyst", "analyse metier", "analyste fonctionnel", "recueil des besoins")),
    ("Requirements Engineering", ("requirements", "exigences", "user requirements")),
    ("UAT / Testing", ("uat", "recette", "recette fonctionnelle", "tests fonctionnels", "cahier de recette", "qa")),
    ("Process Mapping", ("process mapping", "cartographie des processus", "bpmn", "as-is", "to-be", "reingenierie")),
    ("Process Improvement", ("process improvement", "amelioration continue", "continuous improvement", "optimisation des processus")),
    ("Lean", ("lean", "lean management", "kaizen", "vsm")),
    ("Six Sigma", ("six sigma", "green belt", "black belt", "dmaic")),
    ("Change Management", ("change management", "conduite du changement", "accompagnement au changement", "digital adoption", "formation utilisateurs")),
    ("Digital Transformation", ("digital transformation", "transformation digitale", "transformation numerique")),
    ("IT Strategy / Governance", ("it strategy", "strategie it", "it governance", "gouvernance it", "schema directeur", "urbanisation si")),
    ("Operating Model", ("operating model", "target operating model", "organisation")),
    ("Consulting", ("consulting", "conseil", "benchmark", "due diligence", "atelier", "workshops")),
    ("Financial Modeling", ("financial modeling", "modelisation financiere", "business case", "roi")),
    # Data, Analytics & BI
    ("SQL", ("sql", "postgresql", "postgres", "mysql", "tsql", "pl/sql")),
    ("Python", ("python", "pandas", "numpy")),
    ("R", ("rstudio",)),
    ("Excel", ("excel", "vba", "tableaux croises dynamiques", "pivot tables", "power query")),
    ("Google Sheets", ("google sheets", "gsheets")),
    ("Power BI", ("power bi", "powerbi", "dax")),
    ("Tableau", ("tableau software", "tableau desktop", "tableau server")),
    ("Looker", ("looker", "looker studio", "data studio")),
    ("Metabase", ("metabase",)),
    ("Qlik", ("qlik", "qlik sense", "qlikview")),
    ("Snowflake", ("snowflake",)),
    ("BigQuery", ("bigquery",)),
    ("Databricks", ("databricks",)),
    ("dbt", ("dbt",)),
    ("ETL / Data Pipelines", ("etl", "elt", "airflow", "talend", "informatica", "data pipeline")),
    ("Data Governance", ("data governance", "gouvernance des donnees", "data quality", "qualite des donnees", "data steward", "data catalog")),
    ("Master Data / MDM", ("master data", "mdm", "referentiel")),
    ("Palantir", ("palantir", "foundry")),
    ("RGPD / GDPR", ("rgpd", "gdpr", "protection des donnees", "data privacy")),
    ("Statistics", ("statistiques", "statistics", "econometrics", "forecasting", "previsions")),
    # AI & Automation
    ("AI / GenAI / LLM", ("generative ai", "genai", "gen ai", "llm", "llms", "rag", "chatgpt", "openai", "claude", "gemini", "intelligence artificielle", "ai transformation")),
    ("Machine Learning", ("machine learning", "deep learning", "nlp", "scikit-learn", "mlops")),
    ("Prompt Engineering", ("prompt engineering", "prompting")),
    ("Automation / RPA", ("rpa", "uipath", "power automate", "automation anywhere", "automatisation")),
    ("n8n / Make / Zapier", ("n8n", "zapier", "integromat", "workflow automation")),
    ("No-Code / Low-Code", ("no-code", "low-code", "nocode", "lowcode", "airtable", "bubble", "webflow", "retool", "power apps", "power platform")),
    # Software & Cloud Awareness
    ("APIs / REST", ("api", "apis", "rest", "graphql", "webhooks", "json", "postman")),
    ("Git", ("git", "github", "gitlab", "bitbucket")),
    ("Jira", ("jira",)),
    ("Confluence", ("confluence",)),
    ("Azure DevOps", ("azure devops", "ado")),
    ("Linear", ("linear",)),
    ("Miro", ("miro", "mural", "figjam")),
    ("Figma", ("figma", "sketch")),
    ("Notion", ("notion",)),
    ("Asana", ("asana", "trello", "monday.com", "clickup")),
    ("Slack / Teams", ("slack", "microsoft teams", "ms teams")),
    ("SharePoint", ("sharepoint",)),
    ("AWS", ("aws", "amazon web services")),
    ("Azure", ("azure", "microsoft azure")),
    ("GCP", ("gcp", "google cloud")),
    ("Docker", ("docker", "kubernetes", "k8s")),
    ("CI/CD", ("ci/cd", "cicd", "jenkins", "devops")),
    ("Cybersecurity / ISO 27001", ("cybersecurite", "cybersecurity", "iso 27001", "soc 2", "iam", "zero trust")),
    # Enterprise Systems, ERP, CRM & Tools
    ("SAP", ("sap", "s/4hana", "s4hana", "sap mm", "sap sd", "sap fi", "sap ariba")),
    ("Salesforce", ("salesforce", "sfdc", "sales cloud", "service cloud")),
    ("HubSpot", ("hubspot",)),
    ("CRM", ("crm", "dynamics 365", "zoho")),
    ("ERP", ("erp", "oracle", "netsuite", "odoo", "sage", "cegid", "infor", "microsoft dynamics")),
    ("ServiceNow", ("servicenow", "itsm")),
    ("Workday", ("workday",)),
    ("Zendesk / Intercom", ("zendesk", "intercom", "freshdesk")),
    ("Product Analytics", ("amplitude", "mixpanel", "google analytics", "ga4", "hotjar", "segment", "contentsquare")),
    ("Coupa / Jaggaer / Ivalua", ("coupa", "jaggaer", "ivalua", "ariba")),
    # Supply Chain, Procurement, Industrial & ESG
    ("Supply Chain", ("supply chain", "chaine logistique", "logistique", "planification", "s&op", "mrp", "wms", "tms")),
    ("Procurement / Purchasing", ("procurement", "achats", "purchasing", "source-to-pay", "s2p", "p2p", "procure-to-pay", "spend analytics", "sourcing")),
    ("Industry 4.0 / Smart Factory", ("industry 4.0", "industrie 4.0", "smart factory", "usine du futur", "digital manufacturing", "mes", "iot", "iiot")),
    ("Automotive", ("automobile", "automotive", "equipementier", "oem", "tier 1", "tier-1", "iatf")),
    ("Quality / ISO 9001", ("iso 9001", "qualite", "audit qualite", "apqp", "fmea", "amdec")),
    ("ESG / Decarbonization", ("esg", "rse", "csr", "bilan carbone", "decarbonation", "decarbonization", "csrd", "green it", "developpement durable")),
    # Client-facing, Sales & CS
    ("B2B SaaS", ("saas", "b2b saas", "b2b")),
    ("Customer Success", ("customer success", "onboarding", "retention", "churn", "nps", "csat")),
    ("Pre-Sales / Solutions", ("pre-sales", "presales", "avant-vente", "demo", "poc", "solutions engineer", "solutions consultant")),
    ("Business Development", ("business development", "prospection", "account management", "upsell", "cross-sell", "closing", "negotiation", "negociation")),
    ("FinTech / Payments", ("fintech", "payments", "paiements", "banking", "assurance", "insurance", "banque")),
    ("Digital Marketing / SEO", ("seo", "sea", "crm marketing", "growth", "acquisition", "conversion", "funnel")),
    ("Communication / Presentation", ("powerpoint", "presentations", "storytelling", "synthese", "redaction")),
    ("Integration / Middleware", ("integration", "mulesoft", "boomi", "sap pi", "kafka", "edi")),
)


def _compile_alias_re(aliases: tuple[str, ...]) -> re.Pattern[str]:
    ordered = sorted(aliases, key=len, reverse=True)
    body = "|".join(re.escape(a) for a in ordered)
    return re.compile(rf"(?<![a-z0-9]){body}(?![a-z0-9])")


_COMPILED_SKILLS: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (name, _compile_alias_re(aliases)) for name, aliases in SKILL_LEXICON
)


@dataclass
class ExtractedSkills:
    must_have: list[str] = field(default_factory=list)
    nice_to_have: list[str] = field(default_factory=list)

    @property
    def all_skills(self) -> list[str]:
        return dedupe_keep_order([*self.must_have, *self.nice_to_have])


def extract_skills(text: str) -> ExtractedSkills:
    """Extract canonical skills, classifying each as must_have vs nice_to_have."""
    n = norm(text)
    if not n:
        return ExtractedSkills()

    # Fast pre-filter: match full text once so segment scanning only checks skills actually present.
    present = [(name, rx) for name, rx in _COMPILED_SKILLS if rx.search(n)]
    if not present:
        return ExtractedSkills()

    segs = segments(n)
    if not segs:
        return ExtractedSkills(must_have=[name for name, _ in present])

    seen_required: dict[str, bool] = {}
    for seg in segs:
        opt = is_optional(seg)
        for name, rx in present:
            if rx.search(seg):
                prev = seen_required.get(name)
                # Required wins if the skill appears in at least one non-optional clause.
                if prev is None:
                    seen_required[name] = not opt
                elif not opt:
                    seen_required[name] = True

    must = [name for name, req in seen_required.items() if req]
    nice = [name for name, req in seen_required.items() if not req]
    return ExtractedSkills(must_have=must, nice_to_have=nice)


def extract_profile_from_cv_text(
    cv_text: str,
    existing: Optional[CandidateProfile] = None,
    llm_model: Optional[str] = None,
) -> CandidateProfile:
    """Build or update a CandidateProfile from CV text, preserving human-edited preferences."""
    base = existing if existing is not None else CandidateProfile()
    extracted = extract_skills(cv_text)

    merged_skills = dedupe_keep_order([*base.skills, *extracted.all_skills])
    merged_tools = list(base.tools)
    merged_domains = list(base.domains)
    headline = base.headline
    summary = base.summary
    total_years = base.total_years_experience
    education = list(base.education)
    experiences = list(base.experiences)
    achievements = list(base.achievements)
    certifications = list(base.certifications)

    if llm_model:
        try:
            llm_data = _extract_profile_with_ollama(cv_text, llm_model)
        except Exception as exc:
            print(f"[profile] Warning: Ollama CV extraction skipped ({exc}); using deterministic extraction.")
            llm_data = {}
        if isinstance(llm_data, dict):
            headline = headline or str(llm_data.get("headline") or "").strip()
            summary = summary or str(llm_data.get("summary") or "").strip()
            if llm_data.get("total_years_experience") is not None and total_years is None:
                try:
                    total_years = float(llm_data["total_years_experience"])
                except (TypeError, ValueError):
                    pass
            merged_skills = dedupe_keep_order([*merged_skills, *_str_list(llm_data.get("skills"))])
            merged_tools = dedupe_keep_order([*merged_tools, *_str_list(llm_data.get("tools"))])
            merged_domains = dedupe_keep_order([*merged_domains, *_str_list(llm_data.get("domains"))])
            education = dedupe_keep_order([*education, *_str_list(llm_data.get("education"))])
            experiences = dedupe_keep_order([*experiences, *_str_list(llm_data.get("experiences"))])
            achievements = dedupe_keep_order([*achievements, *_str_list(llm_data.get("achievements"))])
            certifications = dedupe_keep_order([*certifications, *_str_list(llm_data.get("certifications"))])

    return CandidateProfile(
        name=base.name,
        headline=headline,
        summary=summary,
        total_years_experience=total_years,
        target_roles=list(base.target_roles),
        languages=dict(base.languages),
        work_modes_accepted=list(base.work_modes_accepted),
        open_to_relocation=base.open_to_relocation,
        needs_visa_sponsorship=base.needs_visa_sponsorship,
        min_salary_eur=base.min_salary_eur,
        preferred_industries=list(base.preferred_industries),
        avoid_domains=list(base.avoid_domains),
        skills=merged_skills,
        tools=merged_tools,
        domains=merged_domains,
        education=education,
        experiences=experiences,
        achievements=achievements,
        certifications=certifications,
    )


def _str_list(val: object) -> list[str]:
    if not isinstance(val, list):
        return []
    return [str(x).strip() for x in val if str(x or "").strip()]


def _extract_profile_with_ollama(cv_text: str, model: str) -> dict:
    import ollama

    prompt = f"""Extract structured facts from this CV. Do NOT invent anything not explicitly written.
Return ONLY valid JSON with this exact schema:
{{
  "headline": "short target headline",
  "summary": "2 concise sentences",
  "total_years_experience": 1.0,
  "skills": ["..."],
  "tools": ["..."],
  "domains": ["..."],
  "education": ["degree - school (year)"],
  "experiences": ["role - company (dates): brief scope"],
  "achievements": ["concrete quantified achievement from CV"],
  "certifications": ["..."]
}}

CV:
\"\"\"
{cv_text[:12000]}
\"\"\""""
    client = ollama.Client(timeout=300)
    try:
        resp = client.chat(
            model=model,
            messages=[{"role": "user", "content": prompt}],
            format="json",
            options={"temperature": 0, "num_ctx": 8192},
            think=False,
        )
    except TypeError:
        resp = client.chat(
            model=model,
            messages=[{"role": "user", "content": prompt}],
            format="json",
            options={"temperature": 0, "num_ctx": 8192},
        )
    raw = (resp["message"]["content"] or "").strip()
    start, end = raw.find("{"), raw.rfind("}")
    if start != -1 and end > start:
        raw = raw[start : end + 1]
    return json.loads(raw)
