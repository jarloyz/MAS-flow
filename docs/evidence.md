# MAS-Flow against the evidence

A condensed English version of an internal report (written 2026-12-13, in Spanish). It keeps evidence apart from inference. Figures marked `(unverified)` were not checked against their primary source or come from secondary summaries or memory. Most own measurements come from one workspace, MAS-Flow itself, so they are circular; section 3b adds two product workspaces. The [Manifesto](../MANIFESTO.md) principles 9 and 10 cite the sections below.

## 1. Summary

- Each piece is backed by published evidence: short budgeted context, small changes, tests run as a gate, early design review, few human approvals scaled by risk, a periodic full suite plus per-change test selection, and measuring instead of trusting perception.
- The central premise is not backed: that a pipeline of about 10 LLM roles programs better than one agent at an equal token budget. Role-based papers (MetaGPT, ChatDev, MapCoder) were measured on function benchmarks without a compute-matched control. On real repositories, simple designs (Agentless, SWE-agent) matched or beat the state of the art cheaply, and Anthropic and Cognition advise against multi-agent setups for code.
- Own data (own measurement): 11 of 12 stories ran on track `full`, median 26 agent results per story, and the architect took 32% of agent time. The security `threat_model` rejected 36% of its runs. The one defect that escaped every gate came from a test-selection gap, found by the daily `verify`, not by a reviewer. All cards are about MAS-Flow itself. Caveat: event counts and transcript counts differ (probable cause unverified), and `stats` reports no cost and no human wait time.
- Inference: the whole is a hypothesis until it is compared with one agent at equal budget (see section 4).

## 2. Phase verdict table

Verdicts are the report's. "Own data" marks own measurements.

| Phase / practice | Verdict | Key evidence |
|---|---|---|
| Pipeline of about 10 LLM roles for code | No evidence (industry guidance points the other way) | No role-ablation at equal budget; tokens explain 80% of variance in Anthropic's multi-agent system; code parallelizes little; Agentless is competitive with a fixed flow |
| Planner: options plus human choice | Weak | Human decisions pay off under ambiguity and risk; no study places gates for agents (DORA) |
| Acceptance criteria in Gherkin | No evidence | 166 BDD papers with "minimal empirical evidence" |
| One researcher returning pointers | Supported (indirect) | Focused prompts beat long ones (Chroma) |
| Product and repository maps as context | Weak | Codebase summaries did not speed up file location; extra context cost 20-23% (arXiv 2602.11988) |
| Architect: plan before code | Supported as early detection; the "cheaper earlier" multiplier is contradicted | Fagan 1976: 82% detection, 25% saving; the cost curve is folklore (Bossavit) |
| Small slices (3-4 files, one layer) | Supported | Short uniform cycles (Fucci); 24-line median change at Google (secondary, unverified); CI |
| Guard `plan_review` | Supported in product | Early inspection is supported, and product plans changed 46% (79) in mudrais, 13% (31) in estudio_video and 8% (26) in masflow-dev (section 3b) |
| Security `threat_model` | Supported | Security does not improve as correctness does (about 45% failures, vendor); 36% own rejections (own data) |
| Security `story_audit` | Lowest yield, a hypothesis to test as a holdout in the pilot | Changed the result in 2% (85) of mudrais runs and 0% (31) of estudio_video runs, on an expensive model in every story (section 3b) |
| Executor writes its own tests | Weak | Tests as prompt help, but fail-to-pass tests are hard (23.6% best, TDD-Bench) and self-validation is biased |
| `checks` per slice = compile only | Weak | Runs no behaviour; the 30 s suite did not run per slice (own data; Machalica) |
| Guard `code_audit` on high-risk slices | Kept on high-risk slices | Tiering by risk is supported (Hannay), and product catches were few but serious logic defects: 4% (202) in mudrais, 6% (87) in estudio_video; AI review comments are acted on 0.9-19.2% (secondary, unverified); see sections 3 and 3b |
| "Would this test fail?" at `story_audit` | Supported in general, not shown by `code_audit` data | Detecting mutants predicts detecting real faults and coverage does not (Just 2014; Inozemtseva), but product `code_audit` catches were logic defects, so the data do not support it for that gate |
| Tester with per-change test selection | Supported in principle; failed in practice | Predictive selection halves cost (Machalica); here `related-tests` maps no Python (own data) |
| Automatic merge on green gates | Supported | Heavy approvals do not cut failures; light review plus tests is better (DORA) |
| Daily `verify` with the full suite | Supported | Selection plus periodic full suite is the industry pattern; it caught the one escape (own data) |
| Few human gates scaled by risk | Supported | DORA: risk-based analysis so only high-risk changes get extra review |
| Tracks fast/standard/full | Supported by design; not applied (11/12 `full`, own data) | Spec-driven flows are disproportionate on small tasks (Bockeler) |
| Context budgets, ephemeral session | Supported | Context rot across 18 models; lost in the middle |
| Model per role | Weak | Opus lead plus sonnet subagents wins at research, not code; token spend dominates |
| Active Rules injected in prompts | Weak but well oriented | Active recall is promising; passive repositories get abandoned; each extra instruction costs |
| Passive lessons log | Contradicted | Such repositories are "rarely reviewed or could even be abandoned" |
| WIP 1 | Weak | Little's law (theory); Kanban evidence is mostly experience reports |
| Two retries, then human or fixer | No evidence | The fixer has 0 runs (own data) |
| Hygiene, card board, sealed plans | No evidence | DORA warns of "measuring at the expense of improving" |
| "Measure, then tune" with `stats` | Supported | Perception errs even in sign (METR); compare against your own baseline |

## 3. code_audit erratum

The report cites two figures for the guard `code_audit` and does not reconcile them:

- `0/46` rejected, with 2 returns to the executor for a `med` finding (report 64 and 221; table row of section 2).
- `3 of 50` runs changed the slice result (report 269), after a correction of an earlier claim that the gate never changed a result.

The figures below are reconciled from `events.jsonl`, counting the guard `code_audit` rows of masflow-dev. There are 62 rows in total and 0 of them with status `rejected`. Through METHOD-4b there are 49 rows and 6 explicit returns to the executor, all with status `warnings`. The figures differ from the report's because the run window differs and the report counted by status only, while a return to the executor is a `warnings` row with a `med` or `high` finding. The report's reading that useful findings are mutation-shaped is withdrawn: the product catches were logic defects (section 3b).

## 3b Product-workspace evidence

Source: `reports/MASFlow frente a la evidencia.md`, section 2 "Evidencia de los workspaces de producto". It is own analysis of `events.jsonl` in two product workspaces, mudrais and estudio_video, with no control group. A gate counts as changing the result when it rejects or returns the slice for a `med` or `high` finding, by an approximate message classification. Rate of runs that changed the result, with the number of runs in parentheses:

| Gate | mudrais | estudio_video | masflow-dev |
|---|---|---|---|
| guard `plan_review` | 46% (79) | 13% (31) | 8% (26) |
| security `story_audit` | 2% (85) | 0% (31) | 8% (24) |
| guard `code_audit` | 4% (202) | 6% (87) | 6% (62) |

Product `code_audit` catches were logic defects (a cart button that allowed a double add, a production backup that gave GO with an empty dump, a logger that lost everything in production), not tests that cannot fail. Product `plan_review` changes include design defects such as a wrong variant price and a deploy without a flag, so the 8% of masflow-dev was the exception.

## 4. What the evidence supports for the whole

- Classic evidence: inspection finds defects early (Fagan 1976, internal case). Mutation detection beats coverage (Just 2014). Review is mostly about participation (Bacchelli & Bird 2013).
- AI evidence: perceived speedup misleads (METR 2025 RCT: 19% slower, believed 20% faster; the 2026 follow-up is "very weak evidence"). DORA 2024 figures are unverified against the report table; Faros and Veracode are vendor data.
- Multi-agent and context evidence: self-correction without external feedback does not help, and models prefer their own output. Gates that run code (tester, `verify`) are the ones that rejected (own data). Generated context files raised cost 20-23% without raising success.
- Proposed experiment (inference, own design): in a product workspace, randomize cards across arms by block. Arm A is MAS-Flow as is; arm C is one agent with the full suite as gate and human review. Preregistered metrics from timestamps: lead time, cost, human attention, escaped defects within 14 days, diff size. About 16 cards per arm detects a 50% difference (80% power, alpha 0.05, own estimate).

## 5. Sources

Own measurements (local, not external evidence):

- The workspace `.masflow/events.jsonl`, `lessons.md`, `board.md`, `verify_log.md` and `masflow.config.json`.
- MAS-Flow `MANIFESTO.md`, `docs/protocol.md`, `docs/workflow.md`, `docs/classifier.md`, `agents/core/`.
- Output of `masflow.py stats` (2026-12-13).

Classic evidence:

- Fagan 1976 (full text): https://www.ida.liu.se/~TDDC90/labs/lab-papers/fagan76.pdf
- Bossavit, The Leprechauns of Software Engineering: https://leanpub.com/leprechauns/read
- Humble on methodologies: https://www.continuousdelivery.com/2012/08/why-software-development-methodologies-suck
- Shull et al. 2002: https://sites.umiacs.umd.edu/node/18453
- Bacchelli & Bird 2013: https://web.eecs.umich.edu/~weimerw/2018-481/readings/codereview.pdf
- Sadowski et al. 2018 (figures via secondary summary, unverified): https://research.google/pubs/modern-code-review-a-case-study-at-google/
- SmartBear/Cisco (vendor): https://smartbear.com/learn/code-review/best-practices-for-peer-code-review/
- McIntosh et al.: https://rebels.cs.uwaterloo.ca/papers/msr2014_mcintosh.pdf
- Hannay et al. 2009: https://www.simula.no/research/effectiveness-pair-programming-meta-analysis
- Rafique & Misic 2013: https://researchr.org/publication/RafiqueM13
- Fucci et al. 2017: https://arxiv.org/abs/1611.05994v1
- BDD mapping study: https://arxiv.org/abs/2305.05567v1
- Inozemtseva & Holmes 2014: https://cs.ubc.ca/~rtholmes/papers/icse_2014_inozemtseva.pdf
- Just et al. 2014: https://homes.cs.washington.edu/~mernst/pubs/mutation-effectiveness-fse2014-abstract.html
- Vasilescu et al. 2015: https://bibtex.github.io/ESEC-FSE-2015-VasilescuYWDF.html
- Hilton et al. 2016: https://cs.uwaterloo.ca/~m2nagapp/courses/CS846/1171/papers/hilton_ase16.pdf
- Abdellatif et al. (lessons learned): https://arxiv.org/pdf/2110.05261
- Goldenson & Herbsleb (CMM): https://kilthub.cmu.edu/articles/report/After_the_Appraisal_A_Systematic_Survey_of_Process_Improvement_its_Benefits_and_Factors_that_Influence_Success/6571850

AI in development:

- METR RCT 2025: https://metr.org/blog/2025-07-10-early-2025-ai-experienced-os-dev-study/
- METR 2026 update: https://metr.org/blog/2026-02-24-uplift-update/
- Copilot field RCTs: https://mitsloan.mit.edu/ideas-made-to-matter/how-generative-ai-affects-highly-skilled-workers
- DORA 2024: https://cloud.google.com/blog/products/devops-sre/announcing-the-2024-dora-report
- DORA 2025: https://cloud.google.com/blog/products/ai-machine-learning/announcing-the-2025-dora-report
- Faros AI 2025 (vendor): https://www.faros.ai/blog/ai-productivity-paradox-report-2025
- Veracode 2025 (vendor): https://www.veracode.com/press-release/ai-generated-code-poses-major-security-risks-in-nearly-half-of-all-development-tasks-veracode-research-reveals/
- Perry et al.: https://arxiv.org/abs/2211.03622
- TDD for code generation (figures from memory, unverified): https://arxiv.org/html/2402.13521v2
- Tests as prompt: https://arxiv.org/html/2505.09027v1
- TDD-Bench Verified: https://arxiv.org/html/2412.02883v1

Multi-agent systems, context and failures:

- MetaGPT (abstract only): https://arxiv.org/abs/2308.00352
- ChatDev: https://arxiv.org/abs/2307.07924
- MapCoder: https://arxiv.org/abs/2405.11403
- Agentless: https://arxiv.org/abs/2407.01489
- SWE-agent: https://arxiv.org/abs/2405.15793
- Anthropic, building effective agents: https://www.anthropic.com/engineering/building-effective-agents
- Anthropic, multi-agent research system: https://www.anthropic.com/engineering/multi-agent-research-system
- Cognition, Don't Build Multi-Agents: https://cognition.com/blog/dont-build-multi-agents
- Bockeler, spec-driven development: https://martinfowler.com/articles/exploring-gen-ai/sdd-3-tools.html
- MAST: https://arxiv.org/abs/2503.13657
- Huang et al., self-correction (search extract and memory, unverified): https://arxiv.org/pdf/2310.01798
- Zhang et al., multi-agent debate: https://arxiv.org/abs/2502.08788
- Panickssery et al., self-preference: https://arxiv.org/abs/2404.13076
- AI review comment uptake (secondary citation, unverified): https://arxiv.org/html/2604.03196v1
- Chroma, Context Rot: https://www.trychroma.com/research/context-rot
- Lost in the Middle: https://arxiv.org/abs/2307.03172
- Evaluating AGENTS.md: https://arxiv.org/html/2602.11988

Bottlenecks and measurement:

- DORA, streamlining change approval: https://dora.dev/capabilities/streamlining-change-approval/
- DORA metrics guide: https://dora.dev/guides/dora-metrics/
- Machalica et al., predictive test selection: https://arxiv.org/abs/1810.05286
