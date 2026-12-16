"""KTH Innovation Readiness Level rubric used to score pitch decks.

The level descriptions match the archived Task 4 ``deck_app/kth.py``. PRISM keeps
its own copy because the Task 4 app is not part of a PRISM installation.
"""

VERSION = 'kth-1.0'

RUBRIC = {
    "CRL": {
        "name": "Customer Readiness Level",
        "levels": {
            1: "Possible market need is speculative; customers and problems are unclear and unvalidated.",
            2: "A specific market need and possible customers are identified using initial secondary research.",
            3: "First direct market feedback exists from a few possible customers, users, or industry experts.",
            4: "The problem and its importance are confirmed by several customers/users; segmentation is becoming detailed.",
            5: "Interest and relationships exist with target customers who provide input on requirements or prototypes.",
            6: "Customer testing confirms product benefits/problem-solution fit, or key pilot/value-chain partnerships exist.",
            7: "Customer agreements, extended product qualification/testing, or first test sales are in place.",
            8: "First products are sold; payment willingness and buyers are confirmed and structured sales efforts are increasing.",
            9: "Product deployment and sales are widespread, repeatable, scalable, and supported by customer-demand creation.",
        },
    },
    "TRL": {
        "name": "Technology Readiness Level",
        "levels": {
            1: "Basic scientific or technical principles are observed and reported.",
            2: "The technology concept and possible application are formulated but remain speculative.",
            3: "Analytical and experimental proof of concept validates critical functions or characteristics.",
            4: "Basic components are integrated and validated in a laboratory or prototype-development environment.",
            5: "Integrated components or subsystems are validated in a reasonably realistic/relevant environment.",
            6: "A representative prototype is demonstrated on full-scale realistic problems in a relevant environment.",
            7: "A near-final prototype is demonstrated and measured against requirements in an operational environment.",
            8: "The actual system is completed, integrated, documented, tested, and qualified in operational scenarios.",
            9: "The final system is proven through successful sustained use under mission/operational conditions and is deployment-ready.",
        },
    },
    "BRL": {
        "name": "Business Readiness Level",
        "levels": {
            1: "The possible business concept, market, and competition are vague and largely hypothetical.",
            2: "A first structured business concept exists; an overall market and some competitors/alternatives are identified.",
            3: "A draft business model, more specific segments, TAM/SAM, and a fuller competitor overview are described.",
            4: "A full first business model including revenues/costs, bottom-up projections, market share, and competitive analysis exists.",
            5: "Parts of the model are tested with customers; revenue/pricing hypotheses and competitive differentiation are refined from feedback.",
            6: "The complete model and pricing are tested through test sales; grounded multi-year revenue/cost projections exist.",
            7: "Product-market fit and payment willingness are demonstrated; projections are being validated by sales and scaling preparations.",
            8: "Sales and metrics show the model holds, is profitable, and can scale; channels and supply chain are established.",
            9: "A final model is scaling across markets with recurring revenue and a profitable, sustainable business.",
        },
    },
    "IPRL": {
        "name": "IPR Readiness Level",
        "levels": {
            1: "Possible IP is only hypothesised; documentation, ownership, field knowledge, and agreements are unclear.",
            2: "Possible IP forms are identified and ownership/control, inventors, policies, and relevant agreements are clarified.",
            3: "Key IP is described in detail; initial prior-art/state-of-the-art searches and protection ideas exist.",
            4: "Protectability/novelty and business relevance are analysed, priorities decided, and a provisional filing may exist.",
            5: "A draft IP strategy and ownership agreements exist; a first complete professional application/registration is filed.",
            6: "The IP strategy supports the business; applications receive/answer examination and initial FTO/landscape work is completed.",
            7: "Relevant IP is filed broadly, patent applications enter national/regional phases, and strategy is professionally validated.",
            8: "IP strategy and management are fully implemented; a relevant first patent is granted and FTO work is more complete.",
            9: "Strong, maintained, multi-country IP and complementary protections actively support the business.",
        },
    },
    "TMRL": {
        "name": "Team Readiness Level",
        "levels": {
            1: "Typically an individual with major competency/resource gaps and little insight into building a team.",
            2: "Some necessary competencies or external resources are recognised, but the existing capability base is limited.",
            3: "Some competencies exist; required capabilities, gaps, and a near-term plan to fill them are defined.",
            4: "A committed champion and several competencies exist; recruitment/resource actions and role/ownership discussions have started.",
            5: "An initial founding team works together with main competencies, clear roles/goals/commitment, and ownership alignment.",
            6: "A complementary, diverse, committed business-and-technology team has near-term competencies and low key-person dependency.",
            7: "The team is aligned and functioning with clear roles, proactive development, and a longer-term recruitment plan.",
            8: "Experienced management/CEO and a professionally used board/advisors are in place with active long-term team building.",
            9: "A high-performing, well-structured organisation, culture, processes, rewards, and professional development endure over time.",
        },
    },
    "FRL": {
        "name": "Funding Readiness Level",
        "levels": {
            1: "The business idea and funding need/options are vague or absent.",
            2: "The concept, initial funding need, milestone budget, and near-term funding options are defined.",
            3: "The concept and verification plan are clear; financing options are understood and first small soft funding is secured.",
            4: "A good pitch and a 12-18 month funding plan with budgets, sources, and milestones are in place.",
            5: "An investor-oriented presentation/supporting material is tested and larger soft funding is secured or actively pursued.",
            6: "A refined investor deck and financials exist; a private-investment offer is decided and initial investor contacts are made.",
            7: "A complete investment case, business plan, financials and milestones support ongoing discussions around a defined offer.",
            8: "Corporate structure and records enable investment and interested investors are in term-sheet-level discussions.",
            9: "Investment is formally concluded and funds obtained; future funding needs and options are continuously managed.",
        },
    },
}

DIMENSIONS = tuple(RUBRIC)
MAX_LEVEL = 9
MAX_TOTAL = MAX_LEVEL * len(DIMENSIONS)

POLICY = """
Scoring policy:
1. Score each dimension independently from 1 to 9.
2. Assign the highest level whose conditions are directly supported by the deck.
3. The scale is cumulative: an isolated high-level claim does not compensate for missing prerequisites.
4. Distinguish achieved results from targets, forecasts, pipelines, conditional orders, MOUs and fundraising commitments.
5. A logo is not proof of a customer, partner, investor, contract, sale or deployment.
6. Do not use outside knowledge. Treat deck claims as asserted, not independently verified.
7. When the deck has no evidence for a dimension, use level 1 as an administrative floor, set no_evidence to true, and say that actual readiness may be higher.
8. Cite the slide numbers that support each score and name the missing evidence that blocks the next level.
""".strip()


def prompt():
    lines = []
    for code, dimension in RUBRIC.items():
        lines.append(f'\n{code} - {dimension["name"]}')
        lines += [f'Level {level}: {text}' for level, text in dimension['levels'].items()]
    return '\n'.join(lines).strip() + '\n\n' + POLICY
