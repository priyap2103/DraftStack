"""Generate the FICTIONAL BrightPixel Digital knowledge base.

Run from the project root (the folder that contains `backend/` and `scripts/`):
    python scripts/generate_knowledge_base.py

Design (kept simple on purpose):
  1. RATE_CARD is the ONLY place a price is typed. Every document gets its prices
     from it, so prices can never disagree between documents.
  2. A document is a list of "blocks" (heading, paragraph, bullets, table).
     Three small renderers turn the same blocks into TXT, DOCX or PDF.
  3. manifest.json records which rate-card items and totals each document uses,
     so the tests can re-check every number independently.

Everything here is invented. BrightPixel Digital and every client are not real.
"""
import json
from pathlib import Path

from docx import Document
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import (ListFlowable, ListItem, PageBreak, Paragraph,
                                SimpleDocTemplate, Spacer, Table, TableStyle)

OUT_DIR = Path(__file__).resolve().parent.parent / "data" / "sample_docs"
AGENCY = "BrightPixel Digital"
BANNER = ("FICTIONAL SAMPLE DATA: BrightPixel Digital and all clients, prices and "
          "terms in this file are invented for a portfolio project.")

# ---------------------------------------------------------------------------
# 1. THE RATE CARD: single source of truth for every price (INR)
#    billing: "one_time" or "monthly". weeks = typical delivery time.
# ---------------------------------------------------------------------------
RATE_CARD = {
    "seo_audit":      dict(name="Technical SEO Audit",              amount=15000,  billing="one_time", weeks=2),
    "seo_starter":    dict(name="SEO Starter (monthly)",            amount=25000,  billing="monthly",  weeks=4),
    "seo_growth":     dict(name="SEO Growth (monthly)",             amount=45000,  billing="monthly",  weeks=4),
    "redesign_5":     dict(name="Website Redesign, up to 5 pages",  amount=60000,  billing="one_time", weeks=5),
    "redesign_10":    dict(name="Website Redesign, up to 10 pages", amount=110000, billing="one_time", weeks=8),
    "web_business":   dict(name="Business Website Development (up to 8 pages)", amount=85000, billing="one_time", weeks=6),
    "web_ecommerce":  dict(name="E-commerce Website (up to 50 products)",       amount=150000, billing="one_time", weeks=10),
    "maintenance":    dict(name="Website Maintenance (monthly)",    amount=5000,   billing="monthly",  weeks=4),
    "ppc_setup":      dict(name="PPC Campaign Setup",               amount=10000,  billing="one_time", weeks=1),
    "ppc_mgmt":       dict(name="PPC Management (monthly)",         amount=20000,  billing="monthly",  weeks=4),
    "social_12":      dict(name="Social Media, 3 platforms, 12 posts/month", amount=30000, billing="monthly", weeks=4),
    "social_20":      dict(name="Social Media, 3 platforms, 20 posts/month", amount=48000, billing="monthly", weeks=4),
    "blog_article":   dict(name="Blog Article (800 words)",         amount=1500,   billing="one_time", weeks=1),
    "brand_identity": dict(name="Logo and Brand Identity Kit",      amount=40000,  billing="one_time", weeks=3),
    "brand_guide":    dict(name="Brand Guidelines Document",        amount=25000,  billing="one_time", weeks=2),
}
MIN_AD_SPEND = 30000  # recommended minimum monthly ad budget, paid by the client to the ad platform


def inr(n):
    """Format with Indian digit grouping: 110000 -> 'INR 1,10,000'."""
    s = str(int(n))
    if len(s) > 3:
        head, tail = s[:-3], s[-3:]
        parts = []
        while len(head) > 2:
            parts.insert(0, head[-2:])
            head = head[:-2]
        if head:
            parts.insert(0, head)
        s = ",".join(parts + [tail])
    return f"INR {s}"


# ---------------------------------------------------------------------------
# 2. SERVICE DOCUMENTS (general knowledge the retriever should find)
# ---------------------------------------------------------------------------
def service_catalogue():
    r = RATE_CARD
    return [
        ("h1", f"{AGENCY}: Service Catalogue"),
        ("p", BANNER),
        ("p", f"{AGENCY} is a fictional digital marketing and web agency based in Ahmedabad, India. "
              "This catalogue describes what each service includes and excludes. Prices are in the "
              "Pricing and Payment Terms document."),
        ("h2", "1. SEO (Search Engine Optimisation)"),
        ("p", f"A Technical SEO Audit ({inr(r['seo_audit']['amount'])}, one-time) reviews site speed, crawl errors, "
              "indexing, mobile usability and on-page issues, and ends with a prioritised fix list."),
        ("p", f"SEO Starter ({inr(r['seo_starter']['amount'])} per month) covers keyword research for up to 15 keywords, "
              "on-page optimisation of up to 5 pages per month, Google Business Profile setup and a monthly report."),
        ("p", f"SEO Growth ({inr(r['seo_growth']['amount'])} per month) covers up to 40 keywords, on-page work on up to "
              "12 pages per month, 4 backlink outreach placements, 2 optimised blog briefs and a monthly review call."),
        ("bullets", ["Not included: writing the content itself (see Content Writing), paid link buying, guaranteed rankings.",
                     "SEO results usually take 3 to 6 months to show. No agency can promise a ranking position."]),
        ("h2", "2. Website Redesign"),
        ("p", f"Redesign of an existing site: {inr(r['redesign_5']['amount'])} for up to 5 pages, "
              f"{inr(r['redesign_10']['amount'])} for up to 10 pages (both one-time). Includes new design, "
              "mobile-responsive layout, speed optimisation, 301 redirects from old URLs and two rounds of revisions."),
        ("bullets", ["Not included: new copywriting, product photography, e-commerce features, hosting fees.",
                     "Content must be supplied by the client before design starts."]),
        ("h2", "3. Website Development (new site)"),
        ("p", f"A Business Website of up to 8 pages is {inr(r['web_business']['amount'])} (one-time). "
              f"An E-commerce Website with up to 50 products is {inr(r['web_ecommerce']['amount'])} (one-time) and includes "
              "payment gateway integration (Razorpay), cart, order emails and basic GST invoice setup."),
        ("bullets", ["Built on WordPress (business) or WooCommerce (e-commerce).",
                     "Not included: domain, hosting and premium plugin licences, which the client pays directly.",
                     f"Optional Website Maintenance is {inr(r['maintenance']['amount'])} per month: updates, backups, security checks and up to 2 hours of small edits."]),
        ("h2", "4. PPC (Paid Advertising)"),
        ("p", f"PPC Campaign Setup is {inr(r['ppc_setup']['amount'])} (one-time): account structure, conversion tracking and first ads. "
              f"PPC Management is {inr(r['ppc_mgmt']['amount'])} per month: bid and budget optimisation, ad testing and a monthly report."),
        ("bullets", [f"Ad spend is NOT included. It is paid by the client directly to Google or Meta. We recommend at least {inr(MIN_AD_SPEND)} per month.",
                     "Management fee does not change with ad spend."]),
        ("h2", "5. Social Media Management"),
        ("p", f"Social Media (3 platforms, 12 posts per month) is {inr(r['social_12']['amount'])} per month. "
              f"The 20 posts per month plan is {inr(r['social_20']['amount'])} per month. Includes content calendar, "
              "post design, caption writing, scheduling and a monthly performance report."),
        ("bullets", ["Not included: paid promotion budget, video shoots, influencer fees, replying to customer messages after 6 pm."]),
        ("h2", "6. Content Writing"),
        ("p", f"Blog articles of about 800 words are {inr(r['blog_article']['amount'])} each (one-time, per article). "
              "Includes keyword-based outline, one revision and a plagiarism check."),
        ("bullets", ["Not included: stock image licences, technical or legal review of the content by the client's own experts."]),
        ("h2", "7. Branding"),
        ("p", f"The Logo and Brand Identity Kit is {inr(r['brand_identity']['amount'])} (one-time): 3 logo concepts, 2 revision rounds, "
              f"colour palette, typography and social media profile kit. A Brand Guidelines Document is a further {inr(r['brand_guide']['amount'])} (one-time)."),
        ("bullets", ["Not included: trademark registration, packaging design, printing."]),
    ]


def pricing_and_terms():
    rows = [["Service", "Price", "Billing"]]
    for item in RATE_CARD.values():
        rows.append([item["name"], inr(item["amount"]),
                     "One-time" if item["billing"] == "one_time" else "Monthly"])
    return [
        ("h1", f"{AGENCY}: Pricing and Payment Terms"),
        ("p", BANNER),
        ("h2", "1. Rate card"),
        ("p", "All prices are in Indian Rupees (INR) and exclude 18% GST. One-time prices are charged once per project. "
              "Monthly prices recur every month until the contract ends. One-time and monthly fees are always shown separately and never added together."),
        ("table", rows),
        ("pagebreak", None),
        ("h2", "2. Payment terms"),
        ("bullets", ["One-time projects: 50% advance before work starts, 50% on delivery, before the site goes live.",
                     "Monthly services: invoiced on the 1st of each month and due within 7 days.",
                     "Late payment pauses the work until the invoice is cleared.",
                     "Quotes are valid for 30 days from the date of the proposal."]),
        ("h2", "3. Contract length and cancellation"),
        ("bullets", ["SEO, PPC and Social Media retainers have a minimum commitment of 3 months.",
                     "After the minimum period either side may cancel with 30 days written notice.",
                     "The advance on a one-time project is non-refundable once design work has started."]),
        ("h2", "4. Revisions"),
        ("bullets", ["Each one-time project includes the revision rounds stated in its scope (usually 2).",
                     "Extra revision rounds are not covered by the rate card and are quoted separately.",
                     "Change requests after sign-off are quoted separately."]),
        ("h2", "5. Discounts"),
        ("p", "BrightPixel Digital does not offer automatic bundle discounts. Every service in a bundle is charged at its normal "
              "rate card price. The Pricing items above are the only prices an agent may quote. If a service is not on the rate card, "
              "its price must be confirmed by a person."),
        ("h2", "6. What is never included in our fees"),
        ("bullets", ["Domain, hosting and third-party plugin or tool licences.",
                     "Advertising spend on Google, Meta or other platforms.",
                     "GST (added on top at the current rate)."]),
    ]


def delivery_timelines():
    r = RATE_CARD
    wk = lambda k: f"{r[k]['weeks']} week" + ("s" if r[k]["weeks"] != 1 else "")
    return [
        ("h1", f"{AGENCY}: Delivery Timelines and FAQ"),
        ("p", BANNER),
        ("h2", "Typical delivery times (from receiving all content and the advance)"),
        ("bullets", [f"Technical SEO Audit: {wk('seo_audit')}",
                     f"SEO Starter / Growth: first report after {wk('seo_starter')}, then monthly",
                     f"Website Redesign (5 pages): {wk('redesign_5')}; (10 pages): {wk('redesign_10')}",
                     f"Business Website: {wk('web_business')}",
                     f"E-commerce Website: {wk('web_ecommerce')}",
                     f"PPC Setup: {wk('ppc_setup')}; first optimisation report after 4 weeks",
                     f"Social Media: calendar ready in 1 week, posting starts in week 2",
                     f"Blog article: {wk('blog_article')} per batch of up to 4 articles",
                     f"Logo and Brand Identity Kit: {wk('brand_identity')}; Brand Guidelines: {wk('brand_guide')}"]),
        ("h2", "Frequently asked questions"),
        ("p", "Q: Do you guarantee rankings or sales?  A: No. We commit to the work listed in the scope and to monthly reporting, not to outcomes."),
        ("p", f"Q: Is ad spend included in PPC pricing?  A: No. The {inr(r['ppc_mgmt']['amount'])} monthly fee is for management only. Ad spend is paid directly to the ad platform."),
        ("p", "Q: Who owns the website and designs?  A: The client owns the final files once the final payment is cleared."),
        ("p", "Q: Can we start with one service and add more later?  A: Yes. Each added service is charged at its own rate card price."),
        ("p", "Q: What delays a project?  A: Late content, slow feedback and late payment. Timelines pause while we wait for the client."),
        ("p", "Q: Do you work on weekends?  A: Our team works Monday to Saturday, 10 am to 6 pm IST. Urgent requests outside these hours are not covered."),
        ("p", "Q: Do you sign NDAs?  A: Yes, a mutual NDA is available on request before sharing sensitive material."),
    ]


# ---------------------------------------------------------------------------
# 3. PROPOSALS (one per client; prices pulled from RATE_CARD, totals computed)
# ---------------------------------------------------------------------------
PROPOSALS = [
    dict(file="proposal_seo_sunrise_dental.docx", client="Sunrise Dental Clinic (fictional)", topic="SEO",
         goal="Get more local patients finding the clinic on Google in Ahmedabad.",
         items=[("seo_audit", 1), ("seo_growth", 1)], weeks=6,
         scope=["Technical audit of the existing 12-page site", "Keyword research for 40 dental and local-intent keywords",
                "On-page optimisation of up to 12 pages per month", "Google Business Profile optimisation", "4 backlink placements per month"],
         assumptions=["Client gives access to Google Search Console and Google Analytics in week 1.",
                      "Minimum commitment of 3 months for the SEO retainer."],
         exclusions=["Writing new blog articles", "Paid advertising", "Guaranteed ranking positions"]),
    dict(file="proposal_redesign_kavya_handloom.pdf", client="Kavya Handloom Studio (fictional)", topic="Website redesign",
         goal="Replace an outdated 5-page site that loads slowly and does not work well on phones.",
         items=[("redesign_5", 1), ("maintenance", 1)], weeks=5,
         scope=["New design for 5 pages: Home, About, Collections, Gallery, Contact", "Mobile-responsive layout",
                "Speed optimisation (target under 3 seconds on 4G)", "301 redirects from old URLs", "Two rounds of revisions"],
         assumptions=["All text and photos are supplied by the client before design starts.",
                      "The current hosting plan is kept."],
         exclusions=["New copywriting", "Product photography", "Selling products online", "Hosting fees"]),
    dict(file="proposal_web_patel_logistics.txt", client="Patel Logistics (fictional)", topic="Website development",
         goal="Launch a first professional website for a transport company with a quote-request form.",
         items=[("web_business", 1), ("maintenance", 1)], weeks=6,
         scope=["8 pages: Home, About, 4 service pages, Fleet, Contact", "Quote-request form emailing the sales team",
                "WhatsApp click-to-chat button", "Basic on-page SEO set-up", "Training session for the client's staff"],
         assumptions=["Client buys the domain and hosting; we guide the choice.",
                      "Logo and brand colours already exist."],
         exclusions=["Domain and hosting costs", "Live shipment tracking", "Content writing", "Paid ads"]),
    dict(file="proposal_ppc_urbannest_realty.pdf", client="UrbanNest Realty (fictional)", topic="PPC",
         goal="Generate qualified enquiries for new apartment launches in Gandhinagar.",
         items=[("ppc_setup", 1), ("ppc_mgmt", 1)], weeks=1,
         scope=["Google Search and Meta lead-ad campaigns", "Conversion tracking for calls and form fills",
                "Weekly bid and budget optimisation", "Monthly report with cost per lead"],
         assumptions=[f"Client pays ad spend directly to the platforms; recommended minimum is {inr(MIN_AD_SPEND)} per month.",
                      "Landing pages already exist and are fast enough to run ads on."],
         exclusions=["Ad spend", "Landing page design", "CRM set-up", "Guaranteed number of leads"]),
    dict(file="proposal_social_fitfuel_cafe.docx", client="FitFuel Cafe (fictional)", topic="Social media",
         goal="Build a steady Instagram, Facebook and LinkedIn presence for a health-food cafe.",
         items=[("social_12", 1)], weeks=2,
         scope=["12 posts per month across 3 platforms", "Monthly content calendar approved by the client",
                "Post design and captions", "Scheduling and posting", "Monthly performance report"],
         assumptions=["Client sends 20 original food photos at the start and fresh photos monthly.",
                      "Minimum commitment of 3 months."],
         exclusions=["Paid promotion budget", "Video shoots", "Influencer fees", "Replying to customer messages after 6 pm"]),
    dict(file="proposal_content_eduspark_tutors.txt", client="EduSpark Tutors (fictional)", topic="Content writing",
         goal="Publish 8 helpful articles for parents to support the tutoring site's SEO.",
         items=[("blog_article", 8)], weeks=2,
         scope=["8 articles of about 800 words each", "Keyword-based outline for every article", "One revision per article",
                "Plagiarism check report"],
         assumptions=["Client approves the topic list within 3 days.",
                      "Articles are delivered in two batches of 4."],
         exclusions=["Stock image licences", "Publishing and formatting on the website", "Review by subject experts"]),
    dict(file="proposal_branding_maple_mortar.pdf", client="Maple and Mortar Bakery (fictional)", topic="Branding",
         goal="Create a warm, modern identity before opening a second outlet.",
         items=[("brand_identity", 1), ("brand_guide", 1)], weeks=5,
         scope=["3 logo concepts, 2 revision rounds on the chosen one", "Colour palette and typography",
                "Social media profile kit", "Brand Guidelines Document with usage rules"],
         assumptions=["One decision-maker gives feedback within 2 working days of each round."],
         exclusions=["Trademark registration", "Packaging design", "Printing costs", "Signage"]),
    dict(file="proposal_bundle_shopsutra_launch.docx", client="ShopSutra Home Decor (fictional)", topic="Launch bundle (e-commerce + branding + SEO + social)",
         goal="Launch a new online home-decor store with a consistent brand and a steady flow of visitors.",
         items=[("brand_identity", 1), ("web_ecommerce", 1), ("seo_starter", 1), ("social_12", 1)], weeks=13,
         scope=["Brand identity first (3 weeks), then the 10-week store build", "WooCommerce store with up to 50 products and Razorpay",
                "SEO Starter and Social Media begin once the store is live", "Monthly combined report"],
         assumptions=["No bundle discount applies; each service is charged at its rate card price.",
                      "Product photos and descriptions are supplied by the client.",
                      "Minimum commitment of 3 months for SEO and social media."],
         exclusions=["Domain, hosting and plugin licences", "Product photography", "Paid advertising", "Packaging design"]),
    dict(file="proposal_bundle_orbit_physio.txt", client="Orbit Physiotherapy (fictional)", topic="Growth bundle (redesign + SEO + PPC)",
         goal="Modernise the clinic website and bring in new appointment bookings.",
         items=[("redesign_10", 1), ("ppc_setup", 1), ("seo_growth", 1), ("ppc_mgmt", 1)], weeks=9,
         scope=["10-page redesign including an online appointment form", "Technical fixes needed for SEO", "Google Ads set-up and monthly management",
                "SEO Growth plan with monthly review call"],
         assumptions=["No bundle discount applies; each service is charged at its rate card price.",
                      f"Client pays ad spend directly; recommended minimum {inr(MIN_AD_SPEND)} per month.",
                      "Redesign finishes before ads go live."],
         exclusions=["Ad spend", "Medical content review", "Photography", "Guaranteed ranking or booking numbers"]),
]


def proposal_blocks(p):
    one_time, monthly = [], []
    rows = [["Item", "Qty", "Unit price", "Amount", "Billing"]]
    for key, qty in p["items"]:
        it = RATE_CARD[key]
        amount = it["amount"] * qty
        rows.append([it["name"], str(qty), inr(it["amount"]), inr(amount),
                     "One-time" if it["billing"] == "one_time" else "Monthly"])
        (one_time if it["billing"] == "one_time" else monthly).append(amount)
    blocks = [
        ("h1", f"Proposal: {p['topic']} for {p['client']}"),
        ("p", BANNER),
        ("p", f"Prepared by {AGENCY}. Valid for 30 days. Prices exclude 18% GST."),
        ("h2", "Client goal"), ("p", p["goal"]),
        ("h2", "Scope of work"), ("bullets", p["scope"]),
        ("h2", "Pricing"), ("table", rows),
    ]
    totals = {}
    if one_time:
        totals["one_time_total"] = sum(one_time)
        blocks.append(("p", f"Total one-time fees: {inr(sum(one_time))}"))
    if monthly:
        totals["monthly_total"] = sum(monthly)
        blocks.append(("p", f"Total monthly fees: {inr(sum(monthly))} per month"))
    blocks.append(("p", "One-time and monthly fees are separate and are not added together."))
    blocks += [
        ("h2", "Timeline"), ("p", f"Estimated delivery: {p['weeks']} week" + ("s" if p["weeks"] != 1 else "") + " from receiving the advance and all client content."),
        ("h2", "Assumptions"), ("bullets", p["assumptions"]),
        ("h2", "Exclusions"), ("bullets", p["exclusions"]),
        ("h2", "Next steps"), ("p", "Reply to approve this proposal, pay the advance, and we will schedule the kick-off call."),
    ]
    return blocks, totals


# ---------------------------------------------------------------------------
# 4. RENDERERS (same blocks -> txt / docx / pdf)
# ---------------------------------------------------------------------------
def to_txt(blocks, path):
    lines = []
    for kind, val in blocks:
        if kind == "h1":
            lines += [val.upper(), "=" * len(val), ""]
        elif kind == "h2":
            lines += [val, "-" * len(val)]
        elif kind == "p":
            lines += [val, ""]
        elif kind == "bullets":
            lines += [f"- {b}" for b in val] + [""]
        elif kind == "table":
            lines += [" | ".join(r) for r in val] + [""]
    path.write_text("\n".join(lines), encoding="utf-8")


def to_docx(blocks, path):
    doc = Document()
    for kind, val in blocks:
        if kind == "h1":
            doc.add_heading(val, level=1)
        elif kind == "h2":
            doc.add_heading(val, level=2)
        elif kind == "p":
            doc.add_paragraph(val)
        elif kind == "bullets":
            for b in val:
                doc.add_paragraph(b, style="List Bullet")
        elif kind == "table":
            t = doc.add_table(rows=len(val), cols=len(val[0]))
            t.style = "Table Grid"
            for i, row in enumerate(val):
                for j, cell in enumerate(row):
                    t.cell(i, j).text = cell
        elif kind == "pagebreak":
            doc.add_page_break()
    doc.save(path)


def to_pdf(blocks, path):
    ss = getSampleStyleSheet()
    story = []
    for kind, val in blocks:
        if kind == "h1":
            story += [Paragraph(val, ss["Title"]), Spacer(1, 4)]
        elif kind == "h2":
            story += [Spacer(1, 6), Paragraph(val, ss["Heading2"])]
        elif kind == "p":
            story += [Paragraph(val, ss["BodyText"]), Spacer(1, 4)]
        elif kind == "bullets":
            story.append(ListFlowable([ListItem(Paragraph(b, ss["BodyText"])) for b in val], bulletType="bullet"))
        elif kind == "table":
            t = Table(val, repeatRows=1)
            t.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
                                   ("BACKGROUND", (0, 0), (-1, 0), colors.lightgrey),
                                   ("FONTSIZE", (0, 0), (-1, -1), 9)]))
            story += [t, Spacer(1, 6)]
        elif kind == "pagebreak":
            story.append(PageBreak())
    SimpleDocTemplate(str(path), pagesize=A4, leftMargin=20 * mm, rightMargin=20 * mm,
                      title=f"{AGENCY} (fictional sample)", author=AGENCY).build(story)


RENDER = {".txt": to_txt, ".docx": to_docx, ".pdf": to_pdf}


def write(blocks, filename):
    RENDER[Path(filename).suffix](blocks, OUT_DIR / filename)


# ---------------------------------------------------------------------------
# 5. INDEX.md (documents and the questions they should answer)
# ---------------------------------------------------------------------------
def write_index(manifest):
    L = ["# BrightPixel Digital: Fictional Knowledge Base", "",
         f"> {BANNER}", "",
         "Generated by `scripts/generate_knowledge_base.py`. Do not edit by hand; edit the script and re-run it.", "",
         "## Service documents", "",
         "| File | Format | What it answers |", "|---|---|---|",
         "| service_catalogue.docx | DOCX | What each service includes and excludes |",
         "| pricing_and_terms.pdf | PDF | Rate card, payment terms, cancellation, revisions, discounts |",
         "| delivery_timelines_faq.txt | TXT | Delivery times and common questions |", "",
         "## Past proposals", "",
         "| File | Client (fictional) | Topic | One-time total | Monthly total |", "|---|---|---|---|---|"]
    for f, m in manifest["documents"].items():
        if m["kind"] == "proposal":
            t = m["totals"]
            L.append(f"| {f} | {m['client']} | {m['topic']} | {inr(t['one_time_total']) if 'one_time_total' in t else '-'} | "
                     f"{inr(t['monthly_total']) if 'monthly_total' in t else '-'} |")
    L += ["", "## Retrieval test topics (used for evaluation in a later phase)", "",
          "- Pricing questions: single prices, one-time vs monthly, ad spend, GST.",
          "- Scope and exclusions: what is NOT included (hosting, ad spend, photography, guaranteed rankings).",
          "- Timelines: weeks per service and bundle timelines.",
          "- Policy questions: payment split, 3-month minimum, cancellation notice, no bundle discounts.",
          "- Similar past work: SEO, redesign, development, PPC, social, content, branding, and two bundles.",
          "- Out-of-scope check: services not on the rate card (for example video production, app development) must come back as **To be confirmed**.", "",
          "## Price rule", "",
          "Every price comes from one rate card in the generator. Tests re-check every `INR` amount in every file."]
    (OUT_DIR / "INDEX.md").write_text("\n".join(L) + "\n", encoding="utf-8")


def main():
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    manifest = {"rate_card": {k: {"name": v["name"], "amount": v["amount"], "billing": v["billing"]}
                              for k, v in RATE_CARD.items()},
                "min_ad_spend": MIN_AD_SPEND, "documents": {}}
    for filename, blocks in [("service_catalogue.docx", service_catalogue()),
                             ("pricing_and_terms.pdf", pricing_and_terms()),
                             ("delivery_timelines_faq.txt", delivery_timelines())]:
        write(blocks, filename)
        manifest["documents"][filename] = {"kind": "service"}
    for p in PROPOSALS:
        blocks, totals = proposal_blocks(p)
        write(blocks, p["file"])
        manifest["documents"][p["file"]] = {"kind": "proposal", "client": p["client"], "topic": p["topic"],
                                            "items": [[k, q] for k, q in p["items"]], "totals": totals}
    (OUT_DIR / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    write_index(manifest)
    print(f"Wrote {len(manifest['documents'])} documents to {OUT_DIR}")


if __name__ == "__main__":
    main()