# app/crud/priority_meds.py
from sqlalchemy import String, case, cast, func, not_, or_
from sqlalchemy.orm import Session

from typing import List, Optional
from app.models.main_db import MainDB

CANCER_CATEGORIES = [
    "antineoplastic",
    "antineoplastic agent",
    "antineoplastic agent (protein kinase inhibitor)",
    "antineoplastic (protein kinase inhibitor)",
    "antineoplastic (cell cycle-specific agent)",
    "antineoplastic (folic acid analogue)",
    "antineoplastic (aromatase inhibitor)",
    "antineoplastic (pyrimidine analogue)",
    "antineoplastic agent (taxane)",
    "antineoplastics",
    "antineoplastic (alkylating agent)",
    "antineoplastic agents (protein kinase inhibitors)",
    "antineoplastic agent (proteasome inhibitor)",
    "antineoplastic agent [protein kinase inhibitor (cyclin-dependent kinase (cdk) inhibitor)]",
    "antineoplastic (taxane)",
    "antineoplastic (tyrosine kinase inhibitor)",
    "antineoplastic agent (bcr-abl tyrosine kinase inhibitor)",
    "antineoplastic (protease inhibitor)",
    "detoxifying agent for antineoplastic agent",
    "detoxifying agent for antineoplastic treatment",
    "antineoplastic/gonadotropin-releasing hormone analogue",
    "antineoplastic agents",
    "antineoplastic [anaplastic lymphoma kinase (alk) inhibitor]",
    "antineoplastic agent (platinum compound)",
    "antineoplastic (platinum compound)",
    "antineoplastic (hormone antagonist)",
    "antineoplastic agent (folic acid analogue)",
    "antineoplastic agents (anthracyclines and related substances)",
    "antineoplastic (antimetabolite)",
    "antineoplastic (epidermal growth factor receptor (egfr) tyrosine kinase inhibitor)",
    "antineoplastic agent (kinase inhibitor)",
    "antineoplastic agent (protein kinase inhibitor/cyclin-dependent kinase (cdk) inhibitor)",
    "antineoplastic agents [cd20 (clusters of differentiation 20) inhibitors]",
    "antineoplastic hormone antagonist",
    "antineoplastic and immodulating agents",
    "antineoplastics agents, protein kinase inhibitors",
    "antineoplastic agent (nitrogen mustard analogue)",
    "antineoplastic agents (monoclonal antibodies)",
    "antineoplastic (anthracycline)",
    "antineoplastic agents, protein kinase inhibitors",
    "antineoplastic agent (her2 receptor antagonist",
    "antineoplastic agent/monoclonal antibodies",
    "antineoplastic (hormone antagonist and related agent)",
    "antineoplastic (cell-cycle specific agent)",
    "antineoplastic and immunomodulating agent",
    "antineoplastic (cell cycle specific agent)",
    "antineoplastic agents [cd20 (clusters for differentiation 20) inhibitors]",
    "antineoplastic (cell-cycle specific agents)",
    "antineoplastic agent (protein kinase inhibitor/ cyclin-dependent kinase (cdk) inhibitor)",
    "antineoplastic (cell cycle-nonspecific agent)",
    "antineoplastic agent [phosphatidylinositol-3-kinase (pi3k) inhibitor]",
    "antineoplastic agent (parp inhibitor)",
    "antineoplastic (topoisomerase i inhibitor)",
    "antineoplastic [epidermal growth factor receptor (egfr) tyrosine kinase inhibitor]",
    "antineoplastic/immunomodulating agent (hormone antagonist/related agent)",
    "antineoplastic(podophyllotoxxin derivative)",
    "antineoplastic - tyrosine kinase inhibitors",
    "antineoplastic (anthracycline and related substance)",
    "antineoplastic agent (hedgehog pathway inhibitor)",
    "antineoplastic (proteasome inhibitor)",
    "antineoplastic agent (taxene)",
    "antineoplastic (nitrogen mustard analogue)",
    "antineoplastic agent (poly (adp-ribose) polymerase (parp) inhibitor)",
    "antineoplastic (monoclonal antibody)",
    "antifolate (antineoplastic agent)",
    "antineoplastic agent [poly adp-ribose polymerase (parp) inhibitor]",
    "antineoplastic agents [programmed cell death protein 1/death ligand 1 (pd-1/pd-l1) inhibitors]",
    "antineoplastic agent (monoclonal antibody)",
    "antineoplastic/antiviral",
    "antineoplastic (vinca alkaloid and analouge)",
    "antineoplastic agent (enzyme)",
    "antineoplastic (pyrimidine nucleoside analogue)",
    "antineoplastic (synthetic pyrimidine -based antifolate)",
    "antineoplastic and immunomodulating agent (topoisomerase i inhibitor)",
    "antineoplastic (podophyllotoxin derivatives)",
    "antineoplastic agens (monoclonal antibodies)",
    "antineoplastic ( anthracycline)",
    "tyrosine-kinase inhibitor (antineoplastic)",
    "antineoplastic (anti-metabolite)",
    "antineoplastic (anti-androgen)",
    "antineoplastic agent (heat shock protein 90 inhibitor)",
    "other antineoplastic agent",
    "antineoplastic (andrigen receptor inhibitor)",
    "antineoplastic antibiotic",
    "antineoplastic agents [topoisomerase 1 (top 1) inhibitors]",
    "antineoplastic (hormine antagonist)",
    "antineoplastic (cell cycle-specific agent) [taxane]",
    "antineoplastic agent (folic acid analogues)",
    "antineoplastic agent (alkyl sulfonate)",
    "antineoplastic agent - protein-tyrosine kinase inhibitor",
    "other antineoplastic agents",
    "antineoplastic (non-selective tyrosine kinase inhibitor (tki)",
    "antineoplastic agent (topoisomerase 1 inhibitor)",
    "antineoplastic agent-protein tyrosine inhibitor",
    "antineoplastic agent (anthyacycline and related substance)",
    "antineoplastic agent (anthracycline)",
    "antineoplastic (topoisomerase 1 (top 1) inhibitor)",
    "antineoplastic agents [her2 (human epidermal growth factor receptor 2) inhibitors]",
    "antineoplastic agent (aromatase inhibitor)",
    "antineoplastic agent ( anthracycline & related substance)",
    "antineoplastic agent ( bcr-abl tyrosine kinase inhibitor)",
    "antineoplastic (aromatsase inhibitor)",
    "antineoplastic agent (nitrogen mustrad analogue)",
    "antineoplastic agent (poly (adp-ribose) polymerase inhibitor)",
    "antineoplastic agent (pyrimidine analogues)",
    "antineoplastic injection,sterile",
    "antineoplastic(podophyllotoxin derivative)",
    "antineoplastic agent ( monocional antibodies)",
    "antineoplastic (alkyalating agent)",
    "antineoplastic agent (frî±-directed antibody drug conjugate)",
]

RARE_DISEASE_CATEGORIES = [
    "immunosuppressant",
    "immunosuppressants",
    "selective immunosuppressant",
    "factor viii inhibitor bypassing activity",
    "selective immunosuppressants",
    "immunosuppressants, interleukin inhibitors",
    "human coagulation factor viii",
    "other immunosuppressant",
    "other alimentary tract and metabolism products, enzymes",
    "risdiplam",
    "human coagulation factor ix",
    "recombinant human coagulation factor viii",
    "dried factor viii fraction",
    "immunosupressants, selective immunosuppressants",
    "immunosuppressant (calcineurin inhibitor)",
    "enzymes",
    "immunosuppressant (tumor necrosis factor alpha inhibitor)",
    "immunosuppressant (janus-associated kinase (jak) inhibitor)",
    "immunosuppressants – janus-associated kinase (jak) inhibitor",
    "phenylalanine hydroxylase activator",
    "selective immunosuppressant (janus kinase (jak) 3 inhibitor)",
    "human coagulation factor viii with wfi",
    "onasemnogene abeparvovec",
    "antihaemorrhagic",
    "antihaemorrhagics",
]

RARE_DISEASE_GENERIC_NAMES = [
    "factor viii inhibitor bypassing activity",
    "human coagulation factor viii",
    "risdiplam",
    "human coagulation factor ix",
    "recombinant human coagulation factor viii",
    "dried factor viii fraction",
    "human coagulation factor viii with wfi",
    "onasemnogene abeparvovec",
]


TB_PHARMA_CAT_PATTERNS = [
    "%Antimycobacterial%",
    "%Antituberculosis%",
    "%Anti-Tb%",
    "%Combination of Drugs for Treatment of Tuberculosis%",
]

TB_GEN_NAME_PATTERNS = [
    "%Moxifloxacin hydrochloride%",
    "%Linezolid%",
]

# HIV medicines are matched by ingredient name (single and combination products)
HIV_INGREDIENTS = [
    "abacavir",
    "atazanavir",
    "bictegravir",
    "cabotegravir",
    "cobicistat",
    "darunavir",
    "didanosine",
    "dolutegravir",
    "doravirine",
    "efavirenz",
    "elvitegravir",
    "emtricitabine",
    "enfuvirtide",
    "etravirine",
    "fosamprenavir",
    "fostemsavir",
    "ibalizumab",
    "indinavir",
    "islatravir",
    "lamivudine",
    "lenacapavir",
    "lopinavir",
    "maraviroc",
    "nelfinavir",
    "nevirapine",
    "raltegravir",
    "rilpivirine",
    "ritonavir",
    "saquinavir",
    "stavudine",
    "tenofovir",
    "tipranavir",
    "zalcitabine",
    "zidovudine",
]

# Ritonavir is also part of COVID-19 and hepatitis C combinations
HIV_EXCLUDED_INGREDIENTS = [
    "nirmatrelvir",
    "paritaprevir",
]


def _entry_type_conditions(entry_types: Optional[List[str]]):
    """A NULL or blank entry type counts as ORIGINAL. No selection means all."""
    wanted = [e.strip().upper() for e in (entry_types or []) if e and e.strip()]
    if not wanted:
        return []
    entry_type = func.upper(
        func.coalesce(func.nullif(func.trim(MainDB.DB_ENTRY_TYPE), ""), "ORIGINAL")
    )
    return [entry_type.in_(wanted)]


def _hiv_conditions():
    gen = func.lower(MainDB.DB_PROD_GEN_NAME)
    return [
        MainDB.DB_APP_STATUS == "IN PROGRESS",
        or_(*[gen.like(f"%{name}%") for name in HIV_INGREDIENTS]),
        not_(or_(*[gen.like(f"%{name}%") for name in HIV_EXCLUDED_INGREDIENTS])),
    ]


def _base_conditions(program: str):
    if program == "cancer":
        type_expr = func.trim(MainDB.DB_PROD_PHARMA_CAT)
        return [
            MainDB.DB_APP_STATUS == "IN PROGRESS",
            func.lower(type_expr).in_(CANCER_CATEGORIES),
        ]

    if program == "rare-disease":
        cat_expr = func.lower(func.trim(MainDB.DB_PROD_PHARMA_CAT))
        gen_expr = func.lower(func.trim(MainDB.DB_PROD_GEN_NAME))
        return [
            MainDB.DB_APP_STATUS == "IN PROGRESS",
            (
                cat_expr.in_(RARE_DISEASE_CATEGORIES)
                | gen_expr.in_(RARE_DISEASE_GENERIC_NAMES)
            ),
        ]

    if program == "flu-vaccines":
        return [
            (MainDB.DB_PROD_GEN_NAME.like("%influenza%"))
            | (MainDB.DB_PROD_GEN_NAME.like("%influenzae%")),
            func.lower(func.trim(MainDB.DB_APP_STATUS)) == "in progress",
        ]

    if program == "pneumococcal":
        return [
            MainDB.DB_PROD_GEN_NAME.like("%Pneumococcal%"),
            func.lower(func.trim(MainDB.DB_APP_STATUS)) == "in progress",
        ]

    if program == "tb-meds":
        cat = MainDB.DB_PROD_PHARMA_CAT
        cat_conditions = [cat.like(p) for p in TB_PHARMA_CAT_PATTERNS]
        gen_conditions = [MainDB.DB_PROD_GEN_NAME.like(p) for p in TB_GEN_NAME_PATTERNS]
        return [
            or_(*cat_conditions, *gen_conditions),
            MainDB.DB_APP_STATUS == "IN PROGRESS",
            # DPP-4 inhibitors are diabetes medicines, not TB medicines
            or_(cat.is_(None), not_(func.lower(cat).like("%(dpp-4)%inhibitor%"))),
        ]

    if program == "hiv-meds":
        return _hiv_conditions()

    raise ValueError(f"Unknown priority meds program: {program}")


def _program_conditions(program: str, entry_types: Optional[List[str]] = None):
    """Shared by the breakdowns and the drill-down, so counts always match."""
    return _base_conditions(program) + _entry_type_conditions(entry_types)


def _type_breakdown(db: Session, program: str, type_expr, entry_types):
    total_pending = func.count().label("total_pending")
    type_total = func.sum(func.count()).over(partition_by=type_expr).label("type_total")

    return (
        db.query(
            type_expr.label("type"),
            MainDB.DB_PROD_GEN_NAME.label("generic_name"),
            total_pending,
            type_total,
        )
        .filter(*_program_conditions(program, entry_types))
        .group_by(type_expr, MainDB.DB_PROD_GEN_NAME)
        .order_by(type_total.desc(), type_expr, total_pending.desc())
        .all()
    )


def _count_breakdown(db: Session, program: str, category, entry_types):
    total_count = func.count().label("total_count")

    return (
        db.query(
            category.label("pharma_category"),
            MainDB.DB_PROD_GEN_NAME.label("generic_name"),
            total_count,
        )
        .filter(*_program_conditions(program, entry_types))
        .group_by(MainDB.DB_PROD_GEN_NAME, category)
        .order_by(total_count.desc(), MainDB.DB_PROD_GEN_NAME)
        .all()
    )


def get_cancer_meds_breakdown(db: Session, entry_types=None):
    type_expr = func.trim(MainDB.DB_PROD_PHARMA_CAT)
    return _type_breakdown(db, "cancer", type_expr, entry_types)


def get_rare_disease_breakdown(db: Session, entry_types=None):
    cat_expr = func.lower(func.trim(MainDB.DB_PROD_PHARMA_CAT))
    type_expr = case(
        (
            cat_expr.in_(["immunosuppressant", "immunosuppressants"]),
            "Immunosuppressant",
        ),
        (
            cat_expr.in_(["antihaemorrhagic", "antihaemorrhagics"]),
            "Antihaemorrhagic",
        ),
        else_=func.trim(MainDB.DB_PROD_PHARMA_CAT),
    )
    return _type_breakdown(db, "rare-disease", type_expr, entry_types)


def get_flu_vaccine_breakdown(db: Session, entry_types=None):
    return _count_breakdown(db, "flu-vaccines", MainDB.DB_PROD_PHARMA_CAT, entry_types)


def get_pneumococcal_breakdown(db: Session, entry_types=None):
    return _count_breakdown(db, "pneumococcal", MainDB.DB_PROD_PHARMA_CAT, entry_types)


def get_tb_meds_breakdown(db: Session, entry_types=None):
    return _count_breakdown(db, "tb-meds", MainDB.DB_PROD_PHARMA_CAT, entry_types)


def get_hiv_meds_breakdown(db: Session, entry_types=None):
    category = func.coalesce(
        func.nullif(func.trim(MainDB.DB_PROD_PHARMA_CAT), ""), "Unspecified"
    )
    return _count_breakdown(db, "hiv-meds", category, entry_types)


_COL_ID = MainDB.DB_ID
_COL_DTN = MainDB.DB_DTN
_COL_BRAND = MainDB.DB_PROD_BR_NAME


def get_priority_med_generic_names(db: Session, program: str, entry_types=None):
    """Distinct generic names (with counts) behind a program's grand total."""
    gen = func.trim(MainDB.DB_PROD_GEN_NAME)
    return (
        db.query(gen.label("name"), func.count().label("count"))
        .filter(
            *_program_conditions(program, entry_types),
            MainDB.DB_PROD_GEN_NAME.isnot(None),
            gen != "",
        )
        .group_by(gen)
        .order_by(gen)
        .all()
    )


def get_priority_med_records(
    db: Session,
    program: str,
    search: Optional[str] = None,
    generic_names: Optional[List[str]] = None,
    entry_types: Optional[List[str]] = None,
    page: int = 1,
    page_size: int = 50,
):
    query = db.query(
        _COL_ID.label("db_id"),
        _COL_DTN.label("dtn"),
        MainDB.DB_PROD_GEN_NAME.label("generic_name"),
        _COL_BRAND.label("brand_name"),
    ).filter(*_program_conditions(program, entry_types))

    if generic_names:
        query = query.filter(func.trim(MainDB.DB_PROD_GEN_NAME).in_(generic_names))

    if search and search.strip():
        like = f"%{search.strip()}%"
        query = query.filter(
            or_(
                cast(_COL_DTN, String).ilike(like),
                MainDB.DB_PROD_GEN_NAME.ilike(like),
                _COL_BRAND.ilike(like),
            )
        )

    total = query.count()
    rows = (
        query.order_by(MainDB.DB_PROD_GEN_NAME, _COL_BRAND, _COL_ID)
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )
    return rows, total
