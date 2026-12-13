<img src="dashboard/logo.png" alt="MOSAIC Logo" width="98" align="left" style="box-shadow: 0 2px 4px rgba(0,0,0,0.1); margin-right: 25px; margin-bottom: 10px; margin-top: 20px;"/> 

# **AI-Enhanced Cholera Surveillance Data Mining**

[![License](https://img.shields.io/badge/License-CC%20BY%204.0-lightgrey.svg)](https://creativecommons.org/licenses/by/4.0/)
[![Python](https://img.shields.io/badge/python-3.9+-blue.svg)](https://python.org)
[![Status](https://img.shields.io/badge/status-Active-green.svg)](https://github.com/InstituteforDiseaseModeling/ai-cholera-data-mining)
[![Last Updated](https://img.shields.io/github/last-commit/InstituteforDiseaseModeling/ai-cholera-data-mining?label=last%20updated&color=green)](https://github.com/InstituteforDiseaseModeling/ai-cholera-data-mining)

---

**AI-enhanced data mining for cholera surveillance data to fill missing observations in WHO African Region historical records through systematic multi-agent search, validation, and integration workflows.**

<div align="center">
  <a href="https://docs.idmod.org/ai-cholera-data-mining/">
    <img src="./dashboard/dashboard-preview.png" alt="MOSAIC Dashboard Preview" width="250" style="box-shadow: 0 2px 8px rgba(0,0,0,0.2); transition: all 0.3s ease; cursor: pointer;" onmouseover="this.style.transform='scale(1.025)'; this.style.boxShadow='0 4px 16px rgba(0,0,0,0.3)';" onmouseout="this.style.transform='scale(1)'; this.style.boxShadow='0 2px 8px rgba(0,0,0,0.2)';">
  </a>
  <br>
  <strong><a href="https://docs.idmod.org/ai-cholera-data-mining/">🔗 View Live Dashboard</a></strong>
</div>

---

### **Using the data**

```bash
git clone https://github.com/InstituteforDiseaseModeling/ai-cholera-data-mining.git
pip install -r requirements.txt   # only needed to rebuild or plot; the CSVs need nothing
```

Everything is in `data/{ISO}/` (ISO3 code, e.g. `data/MOZ/`). The weekly series are the
ready-to-use products; the observation files are their inputs.

| File | Level | What it is |
|---|---|---|
| `cholera_weekly_{ISO}.csv` | national | weekly suspected cases and deaths (40 countries) |
| `cholera_adm1_weekly_{ISO}.csv` | province / region / county | weekly series per ADM1 unit (40 countries) |
| `cholera_adm2_weekly_{ISO}.csv` | district (ADM2; DR Congo: health zones) | weekly series per district (38 countries; none for Gambia or Kenya) |
| `cholera_data_jhu.csv`, `cholera_data_who.csv`, `cholera_data_ai.csv` | any | source observations (JHU database, WHO dashboard, AI-collected), one row per reported period |
| `metadata_*.csv` | - | the source behind each observation (`source_index` in the data = `Index` here) |

Reading the weekly files:
- `sCh` = suspected cases. In the sub-national files a missing week means no data, not zero.
  The national files fill weeks with no source as `assumed_zero` (`source` = `none`); drop
  those rows if you want only weeks backed by a source.
- `disaggregation_method`: `observed` = reported for that week; `fourier_*` = a multi-week
  total spread over its weeks with a seasonal template, or in proportion to the province's
  weekly series (`fourier_province_curve`, district files only); `documented_zero` = a source states
  no cases; `inferred_zero` = an explicit zero without documented absence (e.g. JHU annual
  zeros), weaker evidence. Filter on
  it if you only want reported weekly counts.
- `source_span_days` = length of the original report a spread week came from.
- Sub-national series are built only from counts reported at that level (never downscaled
  from national), so they need not sum to the national series; `cholera_adm1_reconciliation_{ISO}.csv`
  compares them week by week, and `cholera_adm*_unallocated_{ISO}.csv` lists rows that could not be placed.
- Units and names: `reference/subnational/adm1_units.csv`, `adm2_units.csv` (current boundaries for all years).
- Method: the dashboard's Methods tab, sections
  [6 (national)](https://docs.idmod.org/ai-cholera-data-mining/dashboard/dashboard.html#methods-national-series)
  and [7 (subnational)](https://docs.idmod.org/ai-cholera-data-mining/dashboard/dashboard.html#methods-subnational-series);
  design notes and known limits: `docs/technical/subnational-weekly-series-plan.md`,
  `docs/technical/district-weekly-series-scope.md`.

Nepal and Bangladesh (`data/NPL/`, `data/BGD/`) are pilot countries outside the 40-country
MOSAIC set. The AI-collected data are not yet validated by human experts: verify before use.

### **Abstract**

This project addresses a critical gap in global cholera surveillance by using the Anthropic Opus 4 LLM to code an advanced agentic AI workflow to systematically mine, validate, 
and integrate official and unofficial cholera data sources. With existing surveillance reporting through the [WHO AWD Dashboard](https://who-global-cholera-and-awd-dashboard-1-who.hub.arcgis.com/) 
and historical reports through the [JHU Cholera Taxonomy Repository](https://cholera-taxonomy.middle-distance.com/) supplying an initial tranche of data (particularly for later time periods), 
our AI data mining focuses on time periods not already represented in these databases. This work directly supports epidemiological modeling in the [MOSAIC framework](https://docs.idmod.org/MOSAIC-docs/), 
which aims to model endemic cholera transmission across the WHO African Region.

### **Introduction**

#### **Problem Statement**

Historical cholera surveillance data in the WHO African Region contains substantial gaps, with approximately 50% of weekly surveillance records missing from official databases spanning 1970 to present. These gaps significantly impair epidemiological modeling accuracy, outbreak prediction capabilities, and evidence-based public health planning across 40 MOSAIC framework countries.

#### **Scope and Coverage**

**Geographic Focus**: 40 MOSAIC Framework Countries in the WHO African Region
- Angola, Burundi, Benin, Burkina Faso, Botswana, Central African Republic, Côte d'Ivoire, Cameroon, Democratic Republic of Congo, Congo, Eritrea, Ethiopia, Gabon, Ghana, Guinea, Gambia, Guinea-Bissau, Equatorial Guinea, Kenya, Liberia, Mali, Mozambique, Mauritania, Malawi, Namibia, Niger, Nigeria, Rwanda, Senegal, Sierra Leone, Somalia, South Sudan, Eswatini, Chad, Togo, Tanzania, Uganda, South Africa, Zambia, Zimbabwe

**Temporal Coverage**: 1970-present with primary focus on the reporting gaps in each country

**Data Sources**: 406 pre-authorized domains across 4 reliability tiers

#### **Objectives**

1. **Gap Identification**: Systematically identify missing surveillance periods across 40 countries
2. **Data Discovery**: Deploy AI agents to mine official reports and unofficial cholera data sources
3. **Quality Assurance**: Implement rigorous 4-stage validation protocols
4. **Integration**: Produce standardized data sets that emulate the formatting of the [JHU Cholera Taxonomy Repository](https://cholera-taxonomy.middle-distance.com/) with enhanced dual-reference indexing
5. **Documentation**: Create comprehensive metadata and with confidence weights for each data source and observation

### **Methods**

#### **Multi-Agent AI Architecture**

The methodology employs a systematic 7-agent workflow, deployed in order by an orchestrator agent, designed for comprehensive data discovery and validation:

**Agent 1**: Baseline enhancement and priority source coverage using the "Ultra-Deep Search Protocol" with deep dive modules for WHO DON reports, WHO WER, UNICEF, and MSF \
**Agent 2**: Geographic expansion around found sources (provincial/district-level data)  
**Agent 3**: Zero-transmission validation and absence period documentation with mandatory cross references  
**Agent 4**: Obscure source exploration and archive mining  
**Agent 5**: Cross-reference integration, source triangulation and conflict resolution  
**Agent 6**: Gap context investigation: non-reporting periods versus true absence  
**Agent 7**: Quality audit, validation, formatting checks, and final reporting  

#### **Ultra-Deep Search Protocol**

- **Multi-engine parallel processing**: 15+ search engines/databases per country
- **Query framework**: 7 mandatory categories, at least 60 queries (3 batches of 20) per agent
- **Advanced techniques**: Citation following, institution deep-dives, country-specific multi-language searches
- **Source validation**: 4-stage quality control with source confidence weighting

#### **Gap-Targeted Intelligence**

- **Priority period targeting**: Focus on specific missing date ranges
- **Surveillance coverage analysis**: Distinguish disease absence vs. reporting gaps
- **Cross-border validation**: Regional consistency checks
- **Temporal stratification**: Decade-specific systematic coverage

#### **Quality Control Framework**

**4-Stage Validation Process**:

1. **Authentication**: URL verification, author credentials, domain validation \
2. **Data Quality**: Epidemiological validation (CFR 0.1-15%, attack rates 0.01-10%) \
3. **Cross-Reference**: Multi-source confirmation for major outbreaks (>1000 cases) \
4. **Duplication**: Systematic detection and resolution protocols \

**Source Reliability Classification**:

- **Level 1 (0.9-1.0)**: WHO, MoH, peer-reviewed journals \
- **Level 2 (0.7-0.9)**: UNICEF, OCHA, established NGOs \
- **Level 3 (0.3-0.6)**: Reputable news, local government reports \
- **Level 4 (0.1-0.3)**: Local media, preliminary reports \

#### **Data Standards**

**Output Format**: JHU-compatible CSV with enhanced dual-reference indexing  
**Geographic Coding**: AFR::{ISO}::{PROVINCE}::{DISTRICT} standardization  
**Metadata Documentation**: 15-column comprehensive source attribution  
**Quality Weighting**: 4-tier confidence scoring (0.1-1.0)

**Data Inclusion Criteria**:

- **Geographic specificity**: Must represent actual administrative units \
- **Quantitative requirements**: Specific case/death counts or validated absence periods \
- **Source authentication**: Working URLs, institutional credibility verification \
- **Cholera-specific**: Disease incidence data only (not vaccination/capacity metrics) \

### **Results and Outputs**

#### **Angola Pilot Study Results**

**Quantitative Achievements**: 

- **Data gap reduction**: 454 of 796 weekly records (57%) enhanced \
- **Sources discovered**: 25 working URLs across 6 source categories \
- **New observations**: 35 data points spanning 1971-2025 \
- **Quality distribution**: 60% Level 1-2 sources, 40% Level 3-4 sources \
- **Validation success**: 94% of extracted data passed all quality stages \

**Key periods filled**: Critical gaps in 2006-2012 and 2016-2018  
**Geographic detail**: Provincial-level data added for major outbreaks

#### **Methodology Validation**

- **Search comprehensiveness**: Multi-engine approach identified sources missed by single-engine searches
- **Quality control effectiveness**: Rigorous validation caught and corrected 12% of initial extractions
- **Duplication prevention**: Systematic checking prevented inclusion of 8 duplicate records
- **Cross-reference validation**: Historical validation identified and resolved 3 data inconsistencies

#### **Data Products**

**Primary Outputs**: 

- **cholera_data_ai.csv**: Enhanced surveillance data with standardized formatting \
- **metadata_ai.csv**: Comprehensive source documentation and validation records \
- **search_report.txt**: Summary of discoveries, gaps filled, and quality assessment \
- **Individual agent logs**: Detailed search and validation documentation \

**Secondary Products**:

- **[Interactive dashboard](https://docs.idmod.org/ai-cholera-data-mining/)**: Real-time progress tracking across all countries \
- **Timeline visualizations**: Coverage plots showing data enhancement impact \

**MOSAIC Framework Integration**:

- Enhanced time series for more complete surveillance records across 40 countries
- Quality-weighted data observations facilitate the modeling weights built into the likelihood functions

### **Installation and Usage**

#### **Prerequisites**
- Python 3.9+ and the packages in `requirements.txt`.
- To run the agent workflow: the Claude Code CLI (`claude`, logged in), `git`, and GNU `timeout`
  (macOS: `brew install coreutils`).
- To rebuild the JHU and WHO baselines (rarely needed; the committed files are the baselines):
  checkouts of `jhu_cholera_data` and `ees-cholera-mapping` next to this repository (or
  `JHU_DATA_PATH` and `WHO_DATA_PATH`), and R (`Rscript`) for `py/import_jhu_archive.py`.

#### **Install and check**
```bash
git clone https://github.com/InstituteforDiseaseModeling/ai-cholera-data-mining.git
cd ai-cholera-data-mining
pip install -r requirements.txt
python3 py/local_only.py --install-hooks      # git hooks that keep local-only files out of commits
python3 py/build_country_profiles.py --check  # reference/country_profiles.json is current
python3 py/validate_quality.py --quiet        # the data gate: exits non-zero on any ERROR
python3 -m pytest -q py/tests                 # the test suite
bash run_all_countries.sh --dry-run           # the run plan and its preflight; changes nothing
```

#### **Running the pipeline**
`run_all_countries.sh` runs the seven-agent workflow as one headless Claude Code process per
country (the `workflow-orchestrator` agent in `.claude/agents/` deploys the other seven). It checks
the machine and the login first, refreshes the shared gap files, records every attempt in
`reference/run_manifest.csv`, retries failures, rebuilds the dashboard after each country and, with
`--publish-progress`, commits and pushes as it goes (branch `main` only).
`bash run_all_countries.sh --help` documents every option.

```bash
bash run_all_countries.sh --dry-run                                     # plan only
bash run_all_countries.sh --unattended --publish-progress --parallel 4  # carry on the current cycle
bash run_all_countries.sh --only ETH --force                            # re-run one country
bash run_all_countries.sh --new-cycle 2027-01 --unattended --publish-progress --parallel 4
                                                                        # start a new cycle of all 40
bash run_all_countries.sh --mode recency --tag 20270115 --unattended    # bring every country up to date
PARALLEL=4 nohup bash py/run_supervisor.sh &                            # relaunch across spend-limit resets
touch STOP                                                              # finish the countries in flight, then stop
```

- **State.** A country whose latest manifest row is `done` or `done_noyield` is skipped, so
  relaunching the same command resumes the run. `dashboard/run_status.html` shows progress.
- **Login.** The preflight refuses to start when the Claude login expires within 72 hours
  (`--login-min-hours`); log in again first.
- **Pilots.** Nepal and Bangladesh run only when named, e.g. `--only NPL`.
- **Baselines.** `cholera_data_jhu.csv` and `cholera_data_who.csv` stay locked during runs
  (`py/protect_baselines.py`). To refresh them: `python3 py/protect_baselines.py unlock`;
  `python3 py/fetch_who_epiweek_calendar.py` (before converting new WHO weeks);
  `python3 py/convert_jhu_to_workflow.py` and/or `python3 py/convert_who_to_workflow.py --refresh`;
  `python3 py/protect_baselines.py lock`; commit.
- **Dashboard.** `bash update_dashboard.sh` rebuilds every figure, series and table and validates
  the result (about six minutes). The runner calls it after each country, so run it by hand only
  outside a run. `bash update_dashboard.sh --publish` also commits and pushes the result (branch
  `main` only), which redeploys GitHub Pages.

### **Repository Structure**

```
ai-cholera-data-mining/
├── run_all_countries.sh              # the pipeline runner (one process per country)
├── update_dashboard.sh               # rebuild and validate the dashboard
├── CLAUDE.md                         # the rules every agent follows
├── .claude/
│   ├── agents/                       # the orchestrator and the seven agents
│   ├── skills/                       # cross-country source harvesting
│   └── settings.json                 # shared permissions and pre-authorized domains
├── data/{ISO}/
│   ├── cholera_data_{jhu,who,ai}.csv     # source observations by layer
│   ├── metadata_{jhu,who,ai}.csv         # source documentation (dual-reference)
│   ├── cholera_presence_ai.csv           # cholera confirmed present, count unknown
│   ├── cholera_weekly_{ISO}.csv          # national weekly series
│   ├── cholera_adm1_weekly_{ISO}.csv     # province weekly series
│   ├── cholera_adm2_weekly_{ISO}.csv     # district weekly series
│   ├── search_log_agent_{1-7}.txt        # agent search logs
│   ├── workflow_state.json               # state handed between agents
│   └── search_report.txt                 # Agent 7's summary
├── dashboard/                        # dashboard, country and run status pages, subnational tab data
├── docs/technical/                   # design notes: dashboard, data standards, subnational series, pilots
├── figures/                          # dashboard, province, district and pilot figures
├── py/                               # pipeline tools, builders and validators (py/README.md)
│   └── tests/                        # pytest suite
├── reference/
│   ├── country_profiles.json         # provinces, cities, languages, ministry domains, seasonality
│   ├── effective_surveillance_*.csv  # gaps left after JHU + WHO + AI (agents target these)
│   ├── priority_sources.txt          # 406 pre-authorized domains in four tiers
│   ├── run_manifest.csv              # one row per country attempt
│   └── subnational/                  # ADM1 and ADM2 units and alias tables
└── templates/
    └── template_search_protocol.txt  # the canonical search methodology
```

### **Contributing**

This project is part of the MOSAIC modeling framework for cholera surveillance enhancement. For contributions/collaborations contact john.giles@gatesfoundation.org

### **License**

This work is licensed under a [Creative Commons Attribution 4.0 International License](https://creativecommons.org/licenses/by/4.0/).
