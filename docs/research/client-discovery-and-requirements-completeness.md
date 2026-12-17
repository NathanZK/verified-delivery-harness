# Structured client discovery and requirements completeness for the dark factory

Status: research, pre-design. Tracking issue: [#18](https://github.com/NathanZK/verified-delivery-harness/issues/18).
Scope: research only. No discovery method is selected here and no questionnaire is proposed.
Relation to code: `harness/discovery.py` is not changed or assessed by this document.

## How to read this document

Every claim carries one of four labels:

- **[E] Established**: stated by a source we opened, within the source's own scope.
- **[R] Research-backed recommendation**: our recommendation, with the sources that support it named.
- **[H] Hypothesis**: our own proposal; no source tests it for this use.
- **[Q] Open question**: needs further investigation.

Every source has a verification status: **Opened** (a researcher fetched and read the page; many pages were abstracts only, and the fetch tool summarises through a small model, so details are second-hand), **Search-only** (seen only as metadata or snippets), or **Unverified** (from memory, not fetched). Only Opened sources support [E] claims. Search-only and Unverified items are listed in [Appendix A](#appendix-a-sources-not-opened-leads-only) as leads and must not be cited as evidence until read.

## 1. Executive summary

1. **No single discovery technique is sufficient, and the literature says so directly.** IREB, Zowghi and Coulin, and Nielsen Norman Group all advise combining techniques by context. The only empirical comparison we read favours interview-based techniques, but from small, mostly lab studies. [E]
2. **What people say needs corroboration.** Interviews depend on memory and produce idealised accounts; observation and artifact analysis are the checks. For an autonomous system the implication is that *descriptive* client statements (how a process works today) are claims until corroborated or confirmed. *Prescriptive* statements (a rule the client owns, a preference) are authoritative but still need confirmation, not corroboration; the ledger should treat the two differently *(review, R11)*. [E for the premise, H for the implication]
3. **Journeys, use cases, scenarios and process maps each cover a different slice and each leaves gaps.** Use cases cover alternate and exception paths well but not business rules or data. Stories defer detail to a conversation that may never be recorded. Example Mapping separates rules, examples and open questions but handles one story at a time. Service blueprints add the backstage and internal actors a customer journey omits. A combined artifact set is more complete than any one format. User journeys are one useful input, not the structure. [E for the gaps, R for combining]
4. **Completeness is not a property any methodology certifies.** ISO/IEC/IEEE 29148 and IEEE 830 define quality characteristics, but we could not open them. Opened sources instead give usable proxies: goal and scope with an explicit end condition (GOV.UK), a typed coverage checklist, open questions as first-class items (Example Mapping red cards), and traceability to origin (Gotel and Finkelstein, search-only). We found no evidence that any one of these detects missing requirements reliably. [E/Q]
5. **Choosing the next question is a decision problem, not only an information problem.** Value-of-information, regret-based elicitation and EVPI-based question ranking all say: score a question by how much it could change the decision, and stop when the expected loss from deciding now is tolerable. LLM studies show models by default under-ask, some over-ask, and that naive asking can hurt. Almost all formal work assumes a bounded hypothesis space and simulated answerers, which requirements discovery lacks. [E for the literature, H for transfer]
6. **The client/engineering boundary is best drawn at consequences versus mechanisms.** Opened sources support eliciting business consequences and scenarios (SEI Quality Attribute Workshops; the Google SRE "Embracing Risk" chapter) and letting engineers translate them into targets and mechanisms (idempotency keys, backoff, SLOs). Quality models and security catalogues (ASVS, STRIDE, LINDDUN, GDPR Art. 25) act as engineer-side derivation prompts, not client questionnaires. [E for the pieces, H for the rule] *(label corrected after review, R10)*
7. **Provenance is the part most likely to be lost, and the part the factory most needs.** Gotel and Finkelstein (search-only) report that weak pre-specification traceability causes most traceability problems. Anthropic's published agent practice (external structured notes, enumerated JSON checklists, update-only status changes) fits a discovery ledger. No published work tests inferred-versus-explicit tagging in LLM interviewing. The Gotel and Finkelstein claim is search-only and therefore [H] until read. [E for Anthropic practice; Q for efficacy] *(label corrected after review, R8)*
8. **Proposed direction (H):** a discovery process built on a typed, persisted *discovery ledger* of claims, each tagged with provenance and status; a coverage model that *prompts* rather than *interrogates*; question selection scored by decision impact, answerability from existing material, and client effort; and an engineering derivation step that emits requirements only with a stated trigger fact, and routes anything it cannot ground back to the ledger as an open question or assumption. This is a hypothesis to be tested, not a selected methodology.

## 2. Research questions and methodology

Research questions (from the issue):

- **RQ1** What established approaches exist for structured client discovery, and how do they compare?
- **RQ2** How can we judge whether enough has been discovered?
- **RQ3** How should the next question be chosen, balancing omissions, duplicates, excess questions and client effort?
- **RQ4** Where is the boundary between what the client is asked and what the factory derives?
- **RQ5** How should statements, evidence, inferences, assumptions, conflicts and unresolved questions be represented and traced?
- **RQ6** How can LLM agents run long discovery reliably?

Method: three parallel source-gathering passes (requirements elicitation and completeness; adaptive questioning and engineering-requirement derivation; LLM-agent discovery), each instructed to cite only pages they opened and to mark everything else. Findings were then synthesised and compared. A single independent review followed (section 9).

Limitations of the method, stated up front:

- **Standards not read.** ISO/IEC/IEEE 29148, IEEE 830, SWEBOK, BABOK, ISO/IEC 25010 and the OMG BPMN and DMN specifications were paywalled or returned errors. Statements about what those standards require come from memory and are marked unverified.
- **Many sources read at abstract level**, via a summarising fetch tool.
- **Wikipedia was used** for use cases, contextual inquiry, KAOS, IBIS, problem frames and value of information. These are secondary; the primary texts (Cockburn, Beyer and Holtzblatt, van Lamsweerde, Jackson, Howard) were not opened.
- **Several primary sources the brief named were not reached**; see Appendix A.
- **Practitioner sources** (NN/g, Mom Test, Cucumber, Fowler, Chroma) are labelled as such and are not treated as empirical evidence.

## 3. Findings

### 3.1 Structured client discovery (RQ1)

**Elicitation techniques come in families, and no family dominates.**

- The IREB elicitation syllabus v3.2 (2024) splits gathering techniques into questioning (interview, questionnaire), observation (field observation, apprenticing, contextual inquiry), collaboration (workshops, crowd-based RE) and artifact-based (system archaeology, perspective-based reading, requirements reuse). It states "good practices in context, but no best practices" and warns that novice observers oversimplify expert work, so observation-derived requirements need review. [E] Source: [IREB CPRE Elicitation Syllabus v3.2](https://hub.ireb.org/legacy/hub-download/media/pages/downloads/cpre-requirements-elicitation-syllabus/951df2e7e7-1733311665/cpre_elicitation_syllabus_en_3.2.pdf) (Opened). Limit: the Advanced-level syllabus, not Foundation.
- Zowghi and Coulin (2005) give per-technique strengths and weaknesses and a technique-versus-activity matrix; they recommend combining techniques. Ethnography is effective but expensive; prototypes elicit feedback but can mislead. [E] Source: [Zowghi & Coulin, *Requirements Elicitation: A Survey of Techniques, Approaches, and Tools*](https://web.eecs.umich.edu/~weimerw/2018-481/readings/requirements.pdf) (Opened). Limit: a 2005 narrative survey, not an empirical comparison.
- Dieste, Lopez and Ramos (updating Davis et al.'s review) find interview-based techniques most effective in the evidence, with laddering close behind; card sorting and protocol analysis rank lower. [E] Source: [Dieste et al.](https://www.inf.puc-rio.br/wer/WERpapers/artigos/artigos_WER08/dieste.pdf) (Opened). Limit: few heterogeneous studies, mostly small lab or student experiments; the authors say group techniques are not covered. Relevance: it supports interview-style questioning as a core channel, but cannot justify excluding the others, and its population (humans interviewing humans) differs from an agent interviewing a client.
- NN/g: interviews depend on unreliable memory, and "how do you usually do X" yields idealised workflows; critical-incident questions work better; triangulate. Field studies reveal workarounds people do not volunteer but are costly and best used early. [E, practitioner] Sources: [Interviewing Users](https://www.nngroup.com/articles/interviewing-users/), [Field Studies](https://www.nngroup.com/articles/field-studies/) (Opened).

**Discovery as problem framing (service design and government guidance).**

- The GOV.UK Service Manual defines discovery as understanding user problems, goals, constraints and policy intent *before* committing to build; reframing proposed solutions as problems; separating hard constraints (legislation, contracts) from soft ones (changeable processes); researching the whole journey including offline channels and operations staff; defining measures of success; and ending in an explicit go/no-go, with "stop" a legitimate outcome. [E] Source: [How the discovery phase works](https://www.gov.uk/service-manual/agile-delivery/how-the-discovery-phase-works) (Opened). Limit: written for UK government services; no deliverable template.
- User needs are evidence-based, solution-neutral, written "I need/want to … so that …", and opinions of non-users are assumptions to test. [E] Source: [Start by learning user needs](https://www.gov.uk/service-manual/user-research/start-by-learning-user-needs) (Opened).
- The Double Diamond separates problem-space (Discover, Define) from solution-space (Develop, Deliver). [E] Source: [Design Council](https://www.designcouncil.org.uk/our-resources/the-double-diamond/) (Opened). Limit: a process metaphor, not an artifact specification.
- Relevance: the GOV.UK end condition ("ending is a decision, not a feeling") and the hard/soft constraint split are directly reusable. Both presuppose human teams and weeks of work.

**Structures for what is captured.**

- *Journey maps*: one actor's point of view, scenario and goal, actions, thoughts, touchpoints; must rest on research, and the analysis should precede the visual. *Service blueprints* add frontstage/backstage action and internal processes, exposing cross-department dependencies a customer-only map hides, one journey at a time. [E, practitioner] Sources: [Customer Journey Mapping](https://www.nngroup.com/articles/customer-journey-mapping/), [Service Blueprints](https://www.nngroup.com/articles/service-blueprints-definition/) (Opened).
- *Personas* help shared vocabulary but encode assumptions unless grounded in research. [E, practitioner] Source: [NN/g Personas](https://www.nngroup.com/articles/persona/) (Opened).
- *Use cases*: primary actor and goal, preconditions, main success scenario, extensions numbered by branching step, which makes alternate and exception paths explicit; weak on non-functional and algorithmic requirements; goal conflicts not analysed. [E, secondary] Source: [Wikipedia: Use case](https://en.wikipedia.org/wiki/Use_case) (Opened). Cockburn's book was not opened.
- *User stories* are placeholders for a conversation; detail is not captured unless the conversation happens and is recorded. [E, practitioner] Source: [Fowler, UserStory](https://martinfowler.com/bliki/UserStory.html) (Opened).
- *Example Mapping* uses cards for story, rules, examples and *questions* (red). Red cards turn unknown unknowns into known unknowns; many rule cards signal splitting. Closest opened structure that separates rules, examples and open questions; one story at a time, no actors or data model. [E, practitioner] Source: [Cucumber](https://cucumber.io/blog/bdd/example-mapping-introduction/) (Opened).
- *EventStorming* is a multidisciplinary workshop format for exploring a domain. [E, thin] Source: [eventstorming.com](https://www.eventstorming.com/) (Opened; the page did not describe formats in detail).
- *Problem Frames* (Jackson) separate wanted effects in the world from machine behaviour and distinguish causal and biddable (human) domains. [E, secondary] Source: [Wikipedia](https://en.wikipedia.org/wiki/Problem_frames_approach) (Opened). Conceptually useful; not a client-facing format.
- *KAOS* derives requirements from goal diagrams; the page notes limited industry use and tooling. [E, secondary] Source: [Wikipedia](https://en.wikipedia.org/wiki/KAOS_(software_development)) (Opened).
- *Contextual inquiry* has four principles (context, partnership, interpretation, focus); IREB independently lists the same. [E, secondary] Source: [Wikipedia](https://en.wikipedia.org/wiki/Contextual_inquiry) (Opened).

**New product versus existing process.** The opened sources do not compare these directly. GOV.UK's emphasis on existing evidence (analytics, call-centre data, support staff) and the IREB artifact-based family suggest that for an *existing* process the first move is document and system analysis, with interviews used to resolve what artifacts cannot show; for a *new* product there is less to analyse and more problem framing is needed. This is our inference. [H]

### 3.2 Discovery completeness (RQ2)

**Reported by sources** (search-only items are reported, not established, until read; label corrected after review, R8).

- Completeness and consistency trade off: raising one can lower the other (Zowghi and Gervasi 2003). [Search-only; cite only after reading.] So completeness is not a quantity to maximise on its own.
- Most traceability problems come from weak *pre-specification* traceability, where a requirement's origin is lost (Gotel and Finkelstein 1994; 100+ practitioners). [Search-only.] If correct, origin is the part to record at the moment of discovery.
- Industry survey (NaPiRE, German first round, 58 respondents, self-reported) corroborated communication flaws and moving targets as problems; incomplete requirements were reported as a leading problem in snippets we did not verify. [E for the abstract] Source: [Mendez Fernandez & Wagner](https://ar5iv.arxiv.org/html/1611.09511) (Opened, partial).
- Syntax and ambiguity controls exist: EARS's five patterns (ubiquitous, event-driven, unwanted behaviour, state-driven, optional feature), where the event-driven and unwanted-behaviour templates force trigger and fault conditions to be stated; and Berry's checklist of linguistic ambiguity sources (quantifiers, and/or scope, pronoun reference, "only/also" placement). [E] Sources: [Terzakis, EARS tutorial](https://www.iaria.org/conferences2013/filesICCGI13/ICCGI_2013_Tutorial_Terzakis.pdf) (Opened; one Rolls-Royce case-study claim is vendor-reported), [Berry, ambiguity](https://cs.uwaterloo.ca/~dberry/ambiguity.html) (Opened, abstract). These fix *form*, not *coverage*.
- GOV.UK supplies an *end condition* for discovery: scope and the decision it serves are defined up front and discovery ends in a go/no-go. [E]
- Example Mapping supplies an *open-question inventory*; its red cards are the closest opened mechanism for making "what we do not know" visible. [E]

**Not established.**

- We could not read ISO/IEC/IEEE 29148 or IEEE 830, so the usual characteristic list (complete, consistent, unambiguous, verifiable, traceable) is unverified. [Q]
- We found **no evidence that any coverage checklist, standard or technique reliably detects *missing* requirements.** The sources give ways to make known gaps visible and to improve the form of stated requirements, not to find unknown unknowns. Whether a combined approach reduces omissions is an open empirical question for this system. [Q]

**Recommendation.** [H, informed by GOV.UK and Example Mapping; the value-of-information and regret-based sources assume a known, bounded set of decisions, so carrying them to open-ended specifications is our extension (review, R12)] Define completeness as *decision-sufficiency relative to a stated purpose*, not as coverage of a universal list: discovery is sufficient when no open question, assumption or unexplored coverage area could change a decision the specification must make, and the client has confirmed the decisions that matter. A coverage model then supplies *prompts for areas not yet examined*, each ending in an explicit state (covered, not applicable with reason, unknown, or deferred). [H for the exact formulation]

### 3.3 Adaptive questioning (RQ3)

**Formal core.** [E]

- Value of information: what a decision-maker would pay for information before deciding; never negative; perfect-information value is the ceiling on any gathering. Source: [Wikipedia: Value of information](https://en.wikipedia.org/wiki/Value_of_information) (Opened, secondary). Howard (1966), Raiffa and Schlaifer, Lindley (1956) and Chaloner and Verdinelli (1995) were not opened.
- Regret-based elicitation: recommend the minimax-regret option; ask queries until worst-case regret falls below tolerance. Source: [Boutilier et al., IJCAI 2005](https://ijcai.org/proceedings/2005/19) (Opened). Limit: simulated users, parametric utility model.
- Computerized adaptive testing: choose the maximally informative item, update, stop when standard error falls below a threshold or a length limit is hit. Source: [Wikipedia: CAT](https://en.wikipedia.org/wiki/Computerized_adaptive_testing) (Opened, secondary). Limit: calibrated item bank, one latent trait.
- EVPI applied to question ranking: a good question is one whose expected answer is useful. Source: [Rao and Daumé III, 2018](https://arxiv.org/abs/1805.04655) (Opened). Limit: ranks candidates from a fixed set, offline.
- Question selection as Bayesian experimental design over the space of viable solutions: [Kobalczyk et al., 2025](https://arxiv.org/abs/2502.04485) (Opened, abstract). Information-gain planning for question choice: [Uncertainty of Thoughts, 2024](https://arxiv.org/abs/2402.03271) (+38.1% average task success; closed hypothesis spaces, simulated answerer) (Opened).

**LLM empirical behaviour.** [E]

- Models rarely ask unprompted and answer wrongly instead: [CLAM](https://arxiv.org/abs/2212.07769). On underspecified software issues, interaction with a simulated user improved resolution by up to 74%, detection of underspecification is weak, specific actionable questions help, and vague or codebase-answerable ones do not; some models ask too few or too many: [Ambig-SWE](https://arxiv.org/html/2502.13069v2). Ten LLMs show consistent under-clarification that worsens with dialogue depth: [ClarifyMT-Bench](https://arxiv.org/html/2512.21120v1). One long-horizon benchmark reports one model over-clarifying and others under-clarifying, with cost-sensitive evaluation of when to ask: [LHAW](https://arxiv.org/html/2602.10525v1) (a search snippet gave a different arXiv ID; 2602.10525 was checked against the arXiv API and is titled "LHAW"). All Opened, mostly abstract-level, simulated users.
- Naively prompting models to ask questions *reduced* accuracy in a clinical setting; abstention-based confidence for when to ask improved accuracy by about 22%: [MediQ](https://arxiv.org/abs/2406.00922) (Opened). This is the clearest evidence that *when to ask* is a separate decision from *what to ask*.
- Practitioner interviewing guidance converges: ask about past incidents and constraints, not hypotheticals or solutions. [NN/g](https://www.nngroup.com/articles/interviewing-users/), [GOV.UK needs](https://www.gov.uk/service-manual/user-research/start-by-learning-user-needs), [Mom Test](https://www.momtestbook.com/) (practitioner only; no empirical claim).
- Respondent burden and satisficing (Krosnick 1991) is search-only. [Q]

**Is maximum information gain the right objective? No, on the evidence we have.** [R/H]

- The decision-theoretic sources optimise the *decision*, not information in general; VoI is zero when no decision changes. That argues for scoring questions by decision impact.
- Regret-based and CAT stopping rules stop when residual loss is tolerable, not when uncertainty is zero.
- Ambig-SWE and LHAW show that questions answerable from available artifacts, or vague ones, are waste; LHAW frames asking as cost-sensitive.
- Nothing we opened models the *client's* effort and attention explicitly, or the fact that clients may answer arbitrarily when asked something they cannot judge. Adding an effort term and a "can the client judge this" term is our own extension. [H]

**Proposed scoring sketch** (not validated): rank a candidate question by (probability the answer changes a specification decision) × (cost of being wrong on that decision) − (client effort) − (cost of the answer being unreliable because the client cannot judge it), subject to "not answerable from provided material or prior answers", "not premature technical", and "not already asked or entailed". [H] This is a design hypothesis to evaluate, not a finding.

### 3.4 Client-facing versus internal engineering discovery (RQ4)

**What the sources support.** [E]

- SEI Quality Attribute Workshops: facilitator-led, stakeholders early, before architecture, producing prioritised, refined *quality attribute scenarios*. Source: [QAW, 3rd ed.](https://www.sei.cmu.edu/library/quality-attribute-workshops-qaws-third-edition/) (Opened). ATAM evaluates architecture against competing quality attributes: [SEI](https://www.sei.cmu.edu/library/the-architecture-tradeoff-analysis-method/) (Opened; detail thin).
- Google SRE "Embracing Risk": availability targets derive from product context (users, revenue link, failure shape), each extra nine costs disproportionately, and the chapter lists questions to ask product owners. Source: [SRE book](https://sre.google/sre-book/embracing-risk/) (Opened). This is the strongest support for "ask about business impact, derive the target".
- Idempotency and retry mechanics are engineering-owned: retries are safe only with idempotent operations and a caller-supplied token; backoff with jitter; stored first result replayed. Sources: [AWS Builders' Library, idempotent APIs](https://aws.amazon.com/builders-library/making-retries-safe-with-idempotent-APIs/), [AWS timeouts/retries/jitter](https://builder.aws.com/content/3EumjoZascWd1oZiEgL8ORlv3qE/timeouts-retries-and-backoff-with-jitter), [Stripe idempotent requests](https://docs.stripe.com/api/idempotent_requests) (all Opened).
- Security and privacy catalogues provide derivation prompts: [OWASP ASVS 5.0](https://asvs.owasp.org/), [NIST SP 800-218](https://csrc.nist.gov/pubs/sp/800/218/final), [STRIDE](https://learn.microsoft.com/en-us/azure/security/develop/threat-modeling-tool-threats), [LINDDUN](https://linddun.org/), [GDPR Art. 25](https://gdpr-info.eu/art-25-gdpr/) (unofficial text), all Opened. Data protection by design must be weighed against context, cost and risk to individuals, which is itself a context-dependent derivation.
- Business rules belong to the business: the [Business Rules Manifesto](https://www.businessrulesgroup.org/brmanifesto.htm) (Opened) holds rules as first-class requirements, declarative, in business language, owned by business experts.
- "Non-functional" is a fuzzy category: most so-called NFRs in 11 industrial specs described system behaviour ([Eckhardt et al.](https://arxiv.org/abs/1611.08868), Opened; the 75% figure is from a snippet). So the boundary should not be "functional vs non-functional".

**Recommended boundary.** [R, resting on QAW, SRE, Business Rules Manifesto, AWS/Stripe]

| Layer | Owner | Examples |
| --- | --- | --- |
| Outcomes, workflows, actors, business rules, constraints, acceptance of results | Client | Who does what; what a refund is allowed to be; which dates and approvals matter |
| Consequences and tolerances, expressed in business terms | Client, asked as scenarios | "What happens to your business if the same refund is issued twice?"; "How long can this be down before customers are affected?" |
| Technical requirements and mechanisms | Factory, derived | Idempotency keys, authorization model, retry/backoff, consistency boundaries, observability, SLO numbers |
| Derivation record | Factory, recorded | Each derived requirement names the client-provided fact(s) that trigger it |

**Rule for derivation without invention.** [H, informed by the above] A technical requirement may enter the specification only if (a) a recorded client fact or an observed property of the target environment triggers it, (b) the derivation names that trigger, and (c) the choice among mechanisms is the factory's. If no trigger exists, the item is not a requirement; if the trigger is uncertain it becomes an open question or an assumption. Where a derivation needs a *business tolerance* that is not on record (for example, the cost of a duplicate), the factory asks the consequence question in business terms, not the mechanism question. No opened source states this rule as such; the SRE chapter and QAW are the nearest.

**Edge cases found in review** (review R21-R27, [H]; none is resolved here):

- A contract or regulator mandates the mechanism itself (approved cryptography, data residency, auditor-required logging): the factory does not choose; add a client-imposed technical constraint row. (R21)
- The client holds technical facts (existing stack, SSO provider, hosting, approved vendors, partner API limits). Asking for these is not pushing engineering onto the client. (R22)
- "Material cost" needs a defined threshold; in practice that threshold is where the boundary sits, because the client owns budget, running cost and lock-in. (R23)
- Clients often cannot answer consequence questions reliably; the SRE chapter itself frames the choice as costed options. Prefer tiered, priced presets over open questions. (R24)
- Retention, consent and deletion are legal or business decisions and belong in the client layer, not only in engineer-side privacy catalogues. (R25)
- Sometimes neither party knows (tax, regulation): route to a third party with authority and record an external-authority provenance class. (R26)
- If the client will operate the system after delivery, observability and operations tooling become client requirements. (R27)

**Caveats.** Recommending mechanisms does not guarantee the client agrees with the trade-off: SRE and ATAM both treat trade-offs as stakeholder-facing decisions. So derived requirements that carry material cost or user-visible behaviour (for example, a lower availability than the client assumed) must be surfaced for client approval as decisions, even though the mechanism is the factory's. [R/H] Standards that would give authoritative quality-characteristic lists (ISO/IEC 25010) were not opened. [Q]

### 3.5 Assumptions, evidence and unresolved questions (RQ5)

**What the opened sources offer.** [E]

- ADRs record context, decision, status and consequences, and *supersede* rather than delete reversed decisions. Source: [Nygard, 2011](https://www.cognitect.com/blog/2011/11/15/documenting-architecture-decisions) (Opened). Limit: no evidence or confidence field.
- IBIS structures discussion as issues (questions), positions (answers) and arguments (pro/con), showing how a decision developed. Source: [Wikipedia](https://en.wikipedia.org/wiki/Issue-based_information_system) (Opened, secondary).
- Example Mapping's red cards record a question instead of guessing; GOV.UK treats unvalidated opinions as assumptions to test.
- Boehm's WinWin negotiation (stakeholders enter win conditions, negotiate agreements) is search-only; Easterbrook on viewpoints, assumption-management literature, and ISO 29148's treatment of TBDs and open issues were not reached. [Q]

**Proposed representation** (our synthesis of ADR, IBIS, Example Mapping and provenance practice). [H]

| Class | Meaning | May appear in the authoritative spec as a requirement? |
| --- | --- | --- |
| Stated | Client said it; source turn recorded; read back and confirmed | Yes |
| Evidenced | Found in a client document or existing system; location recorded | Yes, flagged as corroborated by artifact; confirm where it is a decision |
| Derived | Factory derived it from named trigger facts | Yes, with trigger and derivation; approved if it carries material cost or visible behaviour |
| Assumed | Agent or factory is proceeding as if true, without confirmation | No, only in an "assumptions" section with owner and risk if wrong |
| Conflicted | Two sources disagree | No, until resolved; both claims kept |
| Open | A question whose answer could change a decision | No; blocks closure if decision-relevant |
| Decided | Client approved a decision, with date and supersession pointer | Yes |

Each ledger entry carries: claim text, class, provenance (source turn or document location), trigger facts for derived items, related decision or area, status history (supersede, never overwrite), and whether the client confirmed it. The specification is generated from entries in classes that may appear as requirements, and each requirement links back to its entry. [H]

**Open point.** The authoritative-spec path for "Evidenced but unconfirmed" items (for example, a rule found in an old document that the client no longer follows) is not settled by any source. [Q]

### 3.6 AI-agent-specific discovery risks (RQ6)

**Published vendor practice.** [E, vendor documentation]

- Anthropic: context is a finite resource and recall degrades as it fills; compaction can silently drop details that matter later; structured note-taking outside the window, reloaded after resets, is recommended; sub-agents return condensed summaries. Source: [Effective context engineering for AI agents](https://www.anthropic.com/engineering/effective-context-engineering-for-ai-agents) (Opened). No measurement of what compaction loses.
- Anthropic's long-running-agent harness: an initializer creates a progress file and a JSON feature list (200+ items, all initially failing); later agents may only flip the `passes` field; JSON was chosen because models alter it less than Markdown; named failure modes include "one-shotting" and premature completion. Source: [Effective harnesses for long-running agents](https://www.anthropic.com/engineering/effective-harnesses-for-long-running-agents) (Opened). A coding case study without evaluation numbers.
- The memory tool and its docs: "assume interruption", record progress, pair memory with compaction ("memory preserves the information that must survive summarization"), mark complete only after verification. Source: [Memory tool](https://platform.claude.com/docs/en/agents-and-tools/tool-use/memory-tool) (Opened). It does not address contradiction between entries or provenance.
- Anthropic's multi-agent research system saves the plan to external memory, adds checkpoints and resumability, and names failure modes of continuing after enough was found. Source: [Multi-agent research system](https://www.anthropic.com/engineering/multi-agent-research-system) (Opened).
- OpenAI's Model Spec prefers a best guess with assumptions stated and clarifying questions where appropriate, to avoid unnecessary clarifying questions, to flag assumptions and uncertainty, and to confirm before costly or irreversible actions. Source: [Model Spec 2025-12-18](https://model-spec.openai.com/2025-12-18.html) (Opened, about 100k of 124k characters). General policy, not interview-state design. OpenAI's agents guide, Agents SDK memory documentation and LangGraph persistence docs were not readable.

**Research findings.** [E]

- Multi-turn degradation: average 39% drop versus single-turn across 200k+ simulated conversations; models assume early, jump to solutions, over-rely on early assumptions, and do not recover from a wrong turn. [Laban et al. 2025](https://arxiv.org/abs/2505.06120). Direct support for the premature-settling and contradiction concerns; tasks are generation and QA, not interviewer roles.
- Position and length degradation: [Liu et al. 2023](https://arxiv.org/abs/2307.03172), [RULER](https://arxiv.org/abs/2404.06654); long-term memory about 30% accuracy drop with weak knowledge updates: [LongMemEval](https://arxiv.org/abs/2410.10813) (relevant to answers that change mid-interview). Chroma's context-rot report is vendor-published, not peer-reviewed. [E, secondary]
- Memory architectures: [MemGPT](https://arxiv.org/abs/2310.08560), [Generative Agents](https://arxiv.org/abs/2304.03442); neither is requirements-specific.
- Sycophancy from preference training: [Sharma et al.](https://arxiv.org/abs/2310.13548). Relevance to leading or agreeable paraphrase in interviews is inference; the paper does not test interviews.
- Verification and attribution: [Chain-of-Verification](https://arxiv.org/abs/2309.11495) reduces hallucination via independently answered verification questions (not a fidelity check on a conversation by itself); the [AIS standard](https://arxiv.org/abs/2112.12870) defines human evaluation of whether claims are supported by identified sources, adaptable to "every requirement cites a source turn" but not done in the paper.
- LLMs in requirements engineering: an [SLR of 74 studies](https://arxiv.org/abs/2509.11446) finds elicitation and validation the most common uses, mostly zero/few-shot GPT-family in controlled settings with little industry evaluation. [Elicitron](https://arxiv.org/abs/2404.16045) (simulated users surfacing latent needs), [MARE](https://arxiv.org/abs/2405.03256) (multi-agent, artifact-centered, evaluated on requirements-model correctness), [LLMREI](https://arxiv.org/abs/2507.02564) (interviewer chatbot on 33 simulated stakeholder interviews; human-like interviewer errors; incomplete extraction), [follow-up question generation](https://arxiv.org/abs/2507.02858) (no worse than human, better when guided by mistake types). All use simulated stakeholders or controlled questions, not whole-interview coverage or consistency over long sessions.

**Gaps.** We found no source that evaluates summarisation loss specifically for requirements or interview transcripts; none that tests inferred-versus-explicit tagging or source-turn citation in LLM interviewing; no benchmark of a multi-session LLM interviewer measuring coverage, repetition or contradiction rates; and no verified evidence on LLM-as-judge for discovery completeness. [Q]

**Recommendation.** [R from vendor practice and Laban; H for application] Keep authoritative discovery state *outside* the conversation in a structured ledger updated incrementally and reloaded at each session start; never rely on a conversational summary as the record; make status changes limited and verified, mirroring the "flip only the `passes` field" discipline; have a separate verification pass check each specification statement against its cited source turn (a CoVe/AIS-style check, untested for this use); and give the interviewer role no authority to promote an inference to a stated requirement.

## 4. Comparison of candidate discovery structures

Ratings are our reading of the sources, not measurements, and are [H] overall (review, R13). Cells that depend on unopened sources (BPMN, KAOS obstacles, EventStorming hotspots) are unverified. "Weak/partial/strong" refers to what the structure *naturally* captures if used on its own.

| Structure | Actors/stakeholders | Goals | Workflow/process | Business rules | Alternate/exception paths | Data/entities | Open questions & assumptions | Fits autonomous questioning | Main gap |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| User journey / journey map | Partial (one actor per map) | Strong | Partial (experience, not system) | Weak | Weak | Weak | Weak | Medium: needs research behind it | One actor; omits backstage, rules, failure |
| Service blueprint | Partial (adds internal/backstage actors) | Partial | Strong (frontstage/backstage) | Weak | Weak | Weak | Weak | Medium | One journey at a time |
| Use case (Cockburn-style) | Strong (primary actor) | Strong | Strong (main scenario) | Weak | Strong (numbered extensions) | Weak | Weak | Strong: explicit slots to fill | Rules, data, quality attributes, goal conflict |
| User story | Partial | Partial | Weak | Weak | Weak | Weak | None | Weak alone | Detail deferred to conversation that must be recorded |
| Scenario / storyboard | Partial | Partial | Partial | Weak | Partial (if scenarios chosen for them) | Weak | Weak | Medium | Coverage depends on which scenarios are chosen |
| Process map / BPMN | Partial (roles/lanes) | Weak | Strong | Partial (gateways) | Partial (exceptions if modeled) | Partial | Weak | Medium | Not opened (spec 403); client effort to model |
| Example Mapping | Weak | Partial (story) | Weak | Strong (rules) | Partial (via examples) | Weak | Strong (red cards) | Strong: rules/examples/questions slots | One story at a time; no actors or data |
| EventStorming / DDD | Partial | Weak | Strong (events) | Partial (policies) | Partial (hotspots; unverified) | Partial | Partial (unverified) | Medium; workshop-shaped | Detail unverified; needs domain experts together |
| Goal-oriented (KAOS/i*) | Partial (agents) | Strong | Partial | Partial | Partial (obstacles; unverified) | Weak | Weak | Weak: formal, client-hostile | Limited industry use; not client-facing |
| Problem Frames | Partial (domains) | Strong (wanted effects) | Partial | Weak | Weak | Partial | Weak | Weak | Analyst's lens, not a client format |
| Interview / workshop / observation / document analysis (elicitation *channels*, not structures) | Via any structure | Via any structure | Observation strong | Via any structure | Observation reveals workarounds | Document analysis strong | Via any structure | Channels, not structures | Say vs do; cost; novice interpretation |
| Quality attribute scenarios (QAW) | Strong (stakeholders) | Partial | Weak | Weak | Strong (stimulus/response) | Weak | Partial | Strong for consequences | Engineer-side translation required |

**Reading the matrix.** [H] No row covers every column. Use cases and Example Mapping are the strongest *slot structures* for an agent to fill and check; journeys and blueprints are best as *context* that locates scenarios and exposes backstage actors; process maps and EventStorming are best where the process already exists; quality attribute scenarios cover the consequence layer of section 3.4. This supports choosing by context and combining, not selecting one. Which combination best prevents omissions without excess questioning is untested. [Q]

## 5. Evidence-backed recommendations

Labelled by strength. None is a final design decision.

1. **Do not select a single structure.** Combine an actor/goal/scenario skeleton, a rules-and-examples capture, an exception view, and consequence scenarios, chosen by context (new versus existing process). [R: IREB, Zowghi and Coulin, matrix gaps]
2. **Maintain a persistent discovery ledger outside the conversation**, with class, provenance, status history and confirmation for every claim. [R: Anthropic context-engineering and harness articles, memory-tool docs, Nygard, IBIS; Gotel and Finkelstein is search-only and not relied on]
3. **Define completeness as decision-sufficiency against a stated purpose**, with an explicit end condition and an explicit "stop" outcome, not coverage of a fixed list. [H: informed by GOV.UK, VoI, regret-based stopping; see review R12 and R15, because this alone does not find unknown unknowns]
4. **Treat coverage lists as prompts for unexplored areas that must end in an explicit state**, rather than as a script to ask in order. [H]
5. **Rank candidate questions by decision impact net of answerability and client effort**; suppress questions answerable from supplied artifacts or prior answers. [R: VoI, Rao and Daumé, Ambig-SWE, LHAW; H for the effort and client-judgeability terms]
6. **Separate "whether to ask" from "what to ask".** [R, narrow: MediQ is one clinical study with a simulated patient; CLAM and ClarifyMT-Bench show under-asking but not the decomposition itself (review, R14)]
7. **Ask clients about consequences, constraints and scenarios, not mechanisms**; derive mechanisms with named triggers. [R: QAW, SRE, Business Rules Manifesto, AWS/Stripe]
8. **Require every derived requirement to name its trigger facts; route ungrounded derivations to open questions or assumptions.** [H]
9. **Surface derived items with material cost or visible behaviour for client approval as decisions.** [H, informed by ATAM/SRE trade-off framing]
10. **Verify specification statements against cited source turns in a separate pass; give the interviewer no authority to promote an inference.** [R/H: Anthropic practice, CoVe, AIS; efficacy untested]
11. **Capture a consistent vocabulary and use ambiguity checks (EARS patterns, Berry's categories) on stated requirements.** [R: EARS tutorial, Berry]
12. **Treat descriptive interview claims as unconfirmed until corroborated or confirmed**, preferring artifact analysis first where artifacts exist. [H, premise supported by NN/g, IREB, GOV.UK (review, R9, R11)]

## 6. Unresolved questions and limitations

- **Standards unread.** ISO/IEC/IEEE 29148, IEEE 830, SWEBOK, BABOK, ISO/IEC 25010, OMG BPMN/DMN. Their completeness criteria could change or confirm several recommendations. [Q]
- **Evidence mostly from humans-with-humans or simulated users.** No opened source validates an LLM interviewer against real clients over multiple sessions. [Q]
- **Omission detection unproven.** We found no evidence on how reliably any coverage method finds missing requirements. [Q]
- **Client effort and client-judgeability are not modelled** in any opened source. Our scoring terms are hypotheses. [Q]
- **New versus existing process** discovery strategies are an inference, not a sourced comparison. [Q]
- **Business-impact to technical-target derivation** is supported for availability (SRE) but unverified for RPO/RTO (NIST 800-34 page did not confirm), consistency (Helland unread), or privacy and security beyond catalogue prompts. [Q]
- **Provenance classes** are our synthesis; no source defines this taxonomy. Granularity (claim level versus document level) is undecided. [Q]
- **Conflict handling** (WinWin, viewpoints) not read. [Q]
- **Trust boundary for agent-read client documents** (a client document containing instructions) is a risk we did not research. [Q]
- **Omission detection by inspection** (perspective-based reading, scenario-based inspection) and **hazard analysis** (STPA, FMEA, HAZOP, assurance cases) were not researched and may contradict the claim that nothing detects omissions (review R1, R2). [Q]
- **Stakeholder identification and decision authority** (onion model, RACI, WinWin) were not researched; this document assumes a single client voice (R3). [Q]
- **Survey methodology** (response model, acquiescence, order effects, cognitive pretesting), **mixed-initiative HCI** (Horvitz 1999), **knowledge engineering** (CommonKADS, tacit knowledge), **Volere and RAID logs** as practitioner equivalents of a ledger and completeness template, and **legal requirements extraction** (Breaux and Antón) are missing (R4-R7). [Q]
- **Cost and latency** of a ledger plus verification pass are not estimated. [Q]
- **Source quality.** Several sources are practitioner or Wikipedia. All cited URLs resolved and the 22 cited arXiv IDs were matched to their titles via the arXiv API; this checks identity, not that the summaries of each paper are accurate. The Ruan et al. "Requirements are all you need" paper was not located (arXiv 2406.10101 is a different paper) and is not cited.

## 7. Proposed direction for the dark factory

Hypothesis, offered as the starting point for design and experiment. [H]

1. **A ledger-first discovery process.** The authoritative record is a structured ledger (section 3.5), not a transcript or summary. The conversation is a way to fill it.
2. **Context-shaped skeleton.** On intake, classify the engagement (new product, change to an existing process, or integration) and select a *starting* set of capture structures: actors and goals, scenarios with alternate/exception paths, rules with examples, consequence scenarios. Existing process: begin with document and system analysis. The classification and starting sets are not fixed by this research.
3. **Coverage as a state map.** Areas (actors, goals, workflows, rules, exceptions, data, constraints, consequences, success measures, existing material) each hold an explicit state. "Unknown" is visible and cannot silently become "done".
4. **Question selection by decision impact net of effort.** Candidate questions are generated from open and unexplored items, filtered for duplicates and answerability from the ledger and supplied material, then ranked by (decision impact, error cost, client effort, client judgeability). Technical-mechanism questions are not asked of the client; their business consequences are.
5. **Derivation step.** Engineering requirements are derived from ledger facts using engineer-side checklists (security, privacy, reliability, consistency, observability, integration). Each derived item cites triggers; ungrounded items become open questions or assumptions.
6. **Closure.** Discovery closes when no open or assumed item bears on a decision the specification must make, every decision-bearing claim is confirmed or approved, and the client has reviewed a read-back of the specification with provenance. A "stop or descope" outcome is legitimate.
7. **Verification pass.** An independent pass checks that each requirement's cited source supports it and that no inferred or assumed item is stated as client-confirmed.

**Amendments from the review** (each [H]):

- Closure cannot rest only on items already in the ledger, since unknown unknowns never get there. Add an active omission-generating step before closure (perspective-based review, hazard or misuse-case generation, an adversarial simulated stakeholder). (R15)
- LLM-estimated probabilities and costs in the question score are uncalibrated, and subtracting client effort worsens the documented under-asking bias. Add question floors for high-risk areas (money, personal data, irreversible actions), an explicit question budget, and batching; start with rule-based priority tiers plus LLM ranking inside each tier and compare with the scoring sketch. (R16, R29)
- Confirm decisions and assumptions as a short diff rather than reading back every claim and the full specification, to avoid rubber-stamping. (R17)
- Add a *Delegated* class ("you decide", recording whose decision it was), handling for "I don't know", and an *External authority* class. (R18, R26)
- Route requirements found during build or verification back into the ledger as discovery defects; they are the best signal of what discovery missed. (R19)
- Make the engagement classification revisable. (R20)
- Set an autonomy policy, graded by risk, for which assumptions may proceed when the client is unavailable. (R32)
- Measure how often duplicate and entailment judgments fail. (R30)

This direction is constrained by what the sources support and tested nowhere as a whole. It deliberately defers the question of which capture structures are *primary*, and the question of how many questions this process actually asks.

## 8. Suggested next research and design tasks

(The independent review's prioritised sequence in section 9 governs where it differs from this list.)

1. Read the unread standards and primary sources listed in Appendix A, starting with ISO/IEC/IEEE 29148 and IEEE 830.
2. Define the ledger's data model and the provenance taxonomy; test it against real transcripts of client conversations.
3. Build a small evaluation set: client briefs with known hidden requirements, a simulated client, and metrics for omissions, duplicate questions, unnecessary questions, contradictions and inference-as-stated errors.
4. Prototype and compare a coverage-prompt strategy versus a purely adaptive strategy on that set.
5. Test the question-scoring hypothesis, including the effort and judgeability terms.
6. Design the derivation catalogue (trigger facts to technical requirements) for a bounded domain and check it for inventions.
7. Research agent-read document trust, conflict handling and client approval flows.

## 9. Independent review (Opus Medium)

One review, run at Opus with medium effort, with the full document as input. The reviewer did not spot-check sources on the web; it said the headline figures it recalled (Laban 39%, MediQ about 22%, Uncertainty of Thoughts +38.1%, Ambig-SWE 74%) matched, and that it did not confirm Ambig-SWE's point that codebase-answerable questions do not help. Review recommendations carry IDs (R1-R44). Where the document was changed, the change is tagged with its ID in the text above.

**Assessment.**

- *Coverage and sources.* Honestly disclosed but thin: abstract-level, Wikipedia, practitioner and vendor material. The larger problem is missing areas: requirements inspection and omission-defect detection (perspective-based reading, scenario-based inspection) (R1); safety and hazard analysis (STPA, FMEA, HAZOP, assurance cases) (R2); stakeholder identification and decision authority (onion model, RACI, WinWin) (R3); survey methodology (response model, acquiescence, order effects, pretesting) (R4); mixed-initiative HCI and knowledge engineering (Horvitz, CommonKADS, tacit knowledge) (R5); Volere and RAID logs (R6); legal requirements extraction and indirect prompt injection (R7). These are recorded in section 6; none has been researched yet.
- *Support for conclusions.* Several labels were too strong: search-only sources under "Established" (R8), inconsistent labels between sections (R9, R10), NN/g's descriptive-claims point stretched to prescriptive client statements (R11), decision-sufficiency extended from bounded to open-ended decisions (R12), the matrix labelled [R] while resting on unopened sources (R13), and a recommendation resting on one clinical study (R14). All were corrected in this version.
- *Section 7 approach.* Handles known gaps well but does not prevent omissions: the closure test is circular (R15); the question score uses uncalibrated LLM estimates and pushes toward under-asking (R16); confirmation burden invites rubber-stamping (R17); no Delegated or "I don't know" class (R18); no route back from build-time discoveries (R19); intake classification not revisable (R20). Amendments are listed in section 7.
- *Client/engineering boundary.* Reasonable default; breaks on mandated mechanisms (R21), client-held technical facts (R22), cost thresholds (R23), clients unable to answer consequence questions (R24), retention and consent as client decisions (R25), unknowable external rules (R26), and post-delivery operation by the client (R27). Listed in section 3.4.
- *Practicality.* The ledger, provenance and supersede-not-overwrite are cheap and practical (R28). Expected-value scoring is not reliably computable (R29). Duplicate and entailment detection will sometimes fail (R30). LLM-versus-LLM evaluation is circular and simulated clients are too cooperative, so include difficult clients and a small human pilot (R31). An autonomy policy for an unavailable client is needed (R32).

**Review-recommended follow-up sequence** (R37-R44, with the reviewer's reasons):

1. Fix the document's labels first (R37; done in this version), because later work will cite it.
2. Mine this repository's own delivery history for what was missed and why (R33, R38): first-hand failure data at almost no cost.
3. Targeted reading on omission detection: inspection, STPA, ISO/IEC/IEEE 29148, Volere (R1, R2, R34, R39): the central "nothing detects omissions" claim may be wrong and the closure design depends on it.
4. Define the stakeholder, authority and boundary edge cases (R3, R21-R27, R35, R40): the ledger's classes depend on who may decide what.
5. Draft ledger schema v0 including Delegated and External-authority classes, and test it on real transcripts (R41).
6. Build the evaluation set: briefs with seeded hidden requirements, varied client personas including vague and inconsistent ones, and metrics (R31, R42).
7. Compare questioning strategies (coverage prompts, adaptive, tiered rules) with budgets, question floors and measured confirmation burden (R36, R43).
8. Build the derivation catalogue for one bounded domain, plus document-trust and prompt-injection handling (R44).

**Where this document differs from the reviewer.** None of the review's recommendations was rejected. R33 (mining this repository's history) was not performed as part of this research and remains the suggested first follow-up; the review's pointer to recent commits mentioning real-ticket policy fixes and a discovery fallback matches `git log`, but its relevance has not been examined.

## Appendix A: Sources not opened (leads only)

Search-only (metadata or snippets, not read):

- Chaloner and Verdinelli (1995), Bayesian Experimental Design: A Review, Statistical Science 10(3) — https://projecteuclid.org/euclid.ss/1177009939
- Chajewska, Koller, Parr (AAAI 2000), adaptive utility elicitation
- Krosnick (1991), satisficing, Applied Cognitive Psychology 5(3), DOI 10.1002/acp.2350050305
- Davis et al. (RE 2006), DOI 10.1109/RE.2006.17; Carrizo et al. (2014), DOI 10.1016/j.infsof.2014.01.009; Hickey and Davis (2004); Goguen and Linde (1993) abstract
- Gotel and Finkelstein (ICRE 1994); Zowghi and Gervasi (2003); Mavin et al. (RE 2009, EARS); Boehm et al., WinWin
- Glinz (2007), On Non-Functional Requirements, DOI 10.1109/RE.2007.45
- QuestBench (arXiv 2503.22674), CLAMBER (arXiv 2405.12063), AskBench (arXiv 2602.11199)

Unverified (memory only; not fetched or not readable):

- ISO/IEC/IEEE 29148, IEEE 830, SWEBOK, BABOK, ISO/IEC 25010, IREB Foundation syllabus
- OMG BPMN 2.0 and DMN specifications; Cockburn, Jacobson, Cohn, Patton, Adzic, Wynne, Brandolini, van Lamsweerde, Lapouchnian, Carroll, Sutcliffe
- Howard (1966), Raiffa and Schlaifer, Lindley (1956)
- Helland, *Life beyond distributed transactions*; NIST SP 800-34 BIA/RTO content; ISO 22301; SQUARE; misuse cases; ISO 29134; Cavoukian
- Anthropic *Building effective agents*, *Writing tools for agents*, compaction and context-editing docs; OpenAI practical guide to agents, Agents SDK sessions/guardrails, Structured Outputs, Deep Research system card; LangGraph persistence; Magentic-One ledger design; Reflexion; A-MEM; Perez et al. (2022)
- Tree of Clarifications, ClarQ-LLM, ClarQ, AmbigQA, tau-bench, AgentClinic; Ruan et al. 2024; Ferrari et al. interview-mistake papers; Bano et al.; Easterbrook viewpoints; Hofmann and Lehner, Hooks and Farry, Boehm cost-of-change, Standish/Chaos (treat with caution); Jobs to be Done sources; Cooper's goal-directed design; 18F Methods
