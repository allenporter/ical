# Specification-Driven Verification and Bounded Model Checking

Unit tests work well for individual functions, where you can write down an input and check the expected output. They hold up much worse on stateful business logic, where bugs tend to show up only after a specific three- or four-step sequence of operations.

Formal verification solves that problem by checking properties across all reachable states instead of a handful of examples. In the past, writing formal specifications and proofs took too much specialist effort for most application code. LLMs change the economics enough that a lighter-weight version of the same workflow is practical for everyday projects:

1. Extract rules from authoritative specs and verify every citation mechanically.
2. Turn ambiguities in the spec into explicit policy options.
3. Write short, declarative invariants about what must always be true.
4. Build a small, clean-room in-memory reference model.
5. Run bounded model checking (BFS) and random stateful tests to find short sequences that break an invariant.
6. Run the real implementation side by side against the verified model.

If you are deciding where to spend human review time, **steps 2 and 3 (the policy options and the invariants) are the most important phases to review carefully**. Everything downstream is checked mechanically against them: if the invariants and policy choices reflect what you actually want, bugs in the reference model or production code surface automatically; if an invariant is wrong, the rest of the pipeline will faithfully enforce the wrong thing.

This article walks through how that workflow applies to `ical`'s recurring-event store, alongside brief examples from an e-commerce storefront and a permissions system to show how it transfers to other domains. It also places this approach alongside fuzzers, compiler proofs, and dedicated model checkers, and shows how to run and extend `tests/spec/`.

If you are looking to use `EventStore` or `TodoStore` in an application, start with the [Managing Recurring Events and Todos](store.md) guide. For how `ical` expands recurrence rules and `RECURRENCE-ID` overrides, see [Recurrence Rules & Event Generation](recurrence.md).

## Why Recurring Calendar Editing Is Hard

You do not need to know `ical` or RFC 5545 to follow the problem. Everyone uses recurring meetings, so they look simple on the surface, but the underlying state machine has a lot of sharp edges:

- A repeating meeting is not stored as 52 separate rows. It is stored as one master rule ("every Monday at 9:00 AM for 4 weeks"), plus optional extra dates (`RDATE`), excluded dates (`EXDATE`), and single-instance overrides ("move just next Tuesday's meeting to 3:00 PM").
- Users can edit a single occurrence, the whole series, or "this and all following occurrences" (which truncates the original series and splits off a new one from that point forward).
- Those edits can happen in any order: move one occurrence earlier, delete another, split the series across a Daylight Saving Time transition, then reschedule the whole series.
- RFC 5545 is hundreds of pages long and leaves several client-editing behaviors underspecified, so calendar apps do not all agree on the edge cases.

Writing more example unit tests helps, but it is easy to miss multi-step interactions. The same pattern shows up in billing and refunds, access control, inventory reservations, and approval workflows.

## The Verification Pipeline

Below are the six steps used in `ical`, paired with a short e-commerce storefront analogy (cart, promo codes, checkout, and partial refunds).

### 1. Ground Rules in an Authoritative Source

LLMs are good at reading long specifications and pulling out rules, as long as you keep the scope small and verify that they are not inventing requirements. Breaking a large spec into small, self-contained rule chunks avoids asking an LLM to reason over the entire document at once, which is where misquotes and subtle omissions creep in. Each extracted rule should carry verbatim quotes and exact section and line references back to the source document, checked automatically in CI.

In `ical`, tracked requirements in `docs/rfcs/status/` and invariants in `tests/spec/invariants/` extract focused requirements and cite exact line ranges from bundled copies of RFC 5545, RFC 5546, RFC 6868, RFC 7986, RFC 8536, RFC 8984, RFC 9073, RFC 9253, and `draft-ietf-calext-jscalendar-icalendar` (for example, that `EXDATE` always takes precedence over `RRULE` and `RDATE`). A schema test verifies the quoted text byte-for-byte.

In an e-commerce storefront, rules would similarly cite specific sections of finance policy, PRDs, or payment gateway docs (for example, that cumulative partial refunds must not exceed the captured amount).

### 2. Turn Spec Ambiguities into Explicit Policy Modes

Every real spec has gray areas where two reasonable implementations will behave differently. Rather than letting an engineer or an LLM guess silently, pull each ambiguity out into a named configuration enum with documented options.

In `ical`, when a single occurrence is edited, the store could either create only an override component (`RECURRENCE-ID`) or also add an `EXDATE` to the master. In `tests/spec/modes/`, this is an explicit two-option switch (`RFC_OVERRIDE_ONLY` vs. `LEGACY_DUAL_EXDATE`).

In a storefront, if a customer buys two $30 items with a "$10 off orders over $50" promo (paying $50) and refunds one item, the policy switch decides between prorating the discount ($25 refund) or clawing it back below the minimum ($20 refund). Making those choices explicit gives product, finance, and engineering a short list of concrete decisions to sign off on before implementation.

Keeping a reference model parameterized by several policy axes does not mean your test suite has to run the full Cartesian product of every combination. Five small switches multiply quickly into dozens of configurations, most of which exercise independent behaviors over and over. Testing each non-default policy along its own axis (with the other switches at their defaults) covers every mode at a fraction of the runtime, reserving multi-axis combinations for the few pairs that genuinely interact.

### 3. Write Small, Universal Invariants

In example-based tests, you compute the expected output by hand for each test case. With invariants, you instead state general rules that must hold on every state and across every transition:

- State invariants check a single end state (valid component structure, unique IDs, non-negative balances).
- Transition invariants check `(before, operation, after)` for properties like idempotency, failure atomicity, and scope or frame rules (making sure an edit only modifies what it was supposed to touch).

To keep an invariant from passing trivially because of a bug in the check itself, pair each one with positive examples (must pass) and negative examples (must fail).

In `ical`, state invariants require that every `(UID, RECURRENCE-ID)` pair is unique and that `COUNT` and `UNTIL` are never both set on an `RRULE`. Transition invariants require that editing "this and future" from date `T` onward never adds, removes, or changes any occurrence strictly before `T`, and that a rejected operation leaves the calendar unchanged.

In the storefront analogy, state invariants enforce `0 <= sum(refunds) <= captured_amount` and `reserved_inventory >= 0`, while transition invariants check checkout idempotency, failed-capture rollback, and order isolation.

Each invariant is usually 15 to 30 lines of straightforward code. That is small enough for a human to read and audit directly against the spec, while still checking much larger imperative code.

### 4. Build a Clean-Room In-Memory Reference Model

Next, implement the rules in a small, standalone in-memory model with no production dependencies (no database, no HTTP layer, no serialization framework, and no imports from production code).

In `ical`, `ReferenceStore` in `tests/spec/oracle/` is a standalone Python implementation parameterized by the policy modes, with zero imports from `ical`. In a storefront, this would be a compact in-memory model of `Inventory`, `Cart`, `Order`, `Payment`, and `Refund`.

Keeping the reference model clean-room means it cannot inherit bugs from the production codebase, and keeping it in memory makes it fast enough to run thousands of transitions per second.

### 5. Explore Short Sequences with Bounded Model Checking

Random stateful testing is useful for long traces, but it can run thousands of seeds and still miss a specific three-step sequence. Bounded model checking complements random testing by treating the store as a directed graph where nodes are store states, edges are legal operations (`edit`, `delete`, `split`), and checks are your invariants evaluated on every node and edge.

A breadth-first search (BFS) checker needs four pieces:

1. A FIFO queue that explores all 1-step sequences before any 2-step sequences, and all 2-step before 3-step, so the first violation it hits is a shortest possible counterexample.
2. A small action alphabet that generates a handful of representative moves per item that cross boundaries (such as shifting an occurrence past a neighbor's slot, splitting, or deleting).
3. State deduplication (`seen` set) that keeps meaningful domain fields (event start dates, summaries, `RRULE`s, and `EXDATE`s) while stripping incidental metadata that changes on every step (`dtstamp`, `last_modified`, `created`) and sorting the component list so `[Event A, Event B]` and `[Event B, Event A]` share one key. Otherwise, two paths reaching the same calendar at different timestamps look distinct and the search tree blows up.
4. Small bounds, since most logic bugs already show up on tiny instances (3 occurrences or a 2-item cart, up to depth 3 or 4).

Running a small BFS check against `ical`'s `ReferenceStore` and invariants turned up two real issues in under 90 seconds:

1. An oracle bug at depth 1: on a series with `COUNT=3` (May 1-3) plus an `RDATE` on May 5, splitting "this and future" on May 5 replaced `COUNT=3` with an `UNTIL` just before May 5. That extended the `RRULE` across the gap and created a phantom May 4 occurrence. The declarative invariants caught it without any hardcoded expected timeline.
2. An invariant bug at depth 3: moving occurrence 1 forward (+26h), moving occurrence 3 backward (-22h), and then shifting the whole series (+2 days under `SHIFT_WITH_SERIES`) moved Override 1 onto Override 3's old `RECURRENCE-ID`. The invariant paired before and after overrides by `(UID, RECURRENCE-ID)` and mistakenly compared two different overrides.

In the storefront analogy, BFS on a 2-item cart with a $10 promo finds a 4-step over-refund bug the same way: `apply_promo($10 off $50)` -> `checkout($60 -> $50)` -> `partial_refund(Item 1, $30)` -> `partial_refund(Item 2, $30)`, tripping `sum(refunds) <= captured_amount`.

This illustrates a key benefit of the approach: it finds bugs on either side (the model or the invariant). Because BFS hands back a minimal 1-to-3-step trace, and each invariant is a small check on either the end state or the transition, it usually takes only a minute to inspect the failing invariant and decide whether the model, the invariant, or the action generator is wrong.

### 6. Differentially Test Production Against the Verified Model

Once the reference model and invariants agree across scenarios, BFS, and random walks, plug the real implementation into the same harness behind a thin adapter and run both side by side.

In `ical`, `tests/spec/ical_bridge.py` adapts `ical.store.EventStore` and `ical.store.TodoStore` to the same invariant harness and compares their results against `ReferenceStore`. In a storefront, the real checkout and order service would run against a local test DB and stubbed payment gateway alongside the reference model to catch rounding bugs, missing rollbacks, and stale cache state.

## Another Domain Example: User Content and Permissions

The same structure works for collaboration, social, and document-sharing systems:

| Step | User Content / Permissions Example |
| :--- | :--- |
| Authoritative Spec | Access-control policy, sharing rules, GDPR deletion requirements |
| Policy Modes | When a parent folder is unshared, do direct shares on child docs survive (`KEEP_DIRECT`) or get revoked (`CASCADE_REVOKE`)? |
| Invariants | State: a revoked or blocked user never appears in `effective_readers(doc)`. Transition: editing Doc A never changes permissions on Doc B; a failed ACL update leaves permissions unchanged. |
| BFS Action Alphabet | `create_doc`, `share`, `revoke`, `move_folder`, `transfer_owner`, `soft_delete`, `restore`, `block_user` on 2 users, 2 folders, and 1 doc |
| Typical Bug Found | `share(folder, Bob)` -> `move_doc_out` -> `revoke(folder, Bob)` -> `restore_version` leaves Bob with read access through a stale inherited ACL. |

## How This Relates to Fuzzers, Compilers, and Formal Verification

Articles about "formal verification" often talk about very different tools, from coverage-guided fuzzers to machine-checked assembly proofs. It helps to place them on a spectrum by how much of the input space they cover:

| Level | Tools | What It Gives You | Best Fit |
| :--- | :--- | :--- | :--- |
| Fuzzing & Property-Based Testing | OSS-Fuzz, Atheris, Hypothesis | Samples random or coverage-guided inputs and shrinks failing cases | Stateless parsers and encoders (round-trip `parse(encode(x)) == x`, line-folding invariance, crash freedom) and longer random stateful traces (depth 12-50+) |
| Bounded Model Checking | TLA+ (TLC), Quint, Alloy, Python BFS | Exhaustively checks every combination within finite bounds | Multi-step state machines (recurring edits, checkout/refunds, ACLs, distributed protocols) |
| Deductive Formal Verification | Lean 4, Rocq, Verus, Dafny | Unbounded mathematical proofs over all inputs, checked by a proof kernel | Compilers, OS kernels, C/C++ memory safety at the binary/ISA level, cryptography |

Each level targets a different kind of bug, so it pays to match the technique to the layer you are verifying.

Fuzzers like OSS-Fuzz throw millions of mutated byte streams at an entry point to catch crashes, parser hangs, and assertion failures. For stateless layers like `ical`'s `.ics` parser, wire encoder, and binary `TZif` timezone reader, property-based testing with Hypothesis and fuzzing are a much better fit than BFS: there is no multi-step state machine to explore, and the real bugs live in malformed inputs, encoding edge cases, and round-trip mismatches.

Deductive provers like Rocq or Verus prove universal theorems over compiled binaries or verified source code (for example, proving that a C library compiled to RISC-V can never trigger a memory-safety crash). That is overkill for Python application logic, where the bugs are business-rule contradictions rather than buffer overflows.

Bounded model checking sits in the middle. Dedicated tools like TLA+ (TLC) and Quint shine when designing concurrent or distributed protocols before writing code, where you need millions of states per second or liveness checks ("all replicas eventually converge"). Running BFS directly in Python is slower, but avoids maintaining a second copy of domain logic like `RRULE` expansion, DST rules, or tax rounding, and plugs straight into the production test harness.

## How to Know Which Systems Should Use This

This workflow is not worth the overhead for UI code, simple CRUD endpoints, or glue code. A subsystem is a good candidate when it combines:

1. Multi-step state where operations mutate shared state over time and order matters.
2. Rich interactions between features (such as `RRULE` + `RDATE` + `EXDATE` + `THIS_AND_FUTURE`, or promo codes + partial refunds + tax).
3. Ambiguous or dense specs living in long RFCs, PRDs, or compliance policies with edge cases that teams interpret differently.
4. High cost of silent bugs where wrong state (lost calendar events, over-refunded orders, leaked permissions) is worse than a loud crash.

In most enterprises, that describes the critical 5-10% of the codebase: billing and ledgers, authorization hierarchies, inventory reservations and scheduling, and multi-step approval or offline sync workflows.

## Avoiding an LLM "House of Cards"

If an LLM helps write the rules, invariants, and reference model, the obvious risk is that it makes the same mistake in all three and everything passes anyway. A few mechanical checks keep that in check:

1. Traceable, small rule statements tie each requirement back to a specific section of the source spec rather than asking an LLM to summarize a massive document from memory (and for static text specs like RFCs, you can verify the quoted excerpts byte-for-byte in CI).
2. Positive and negative examples on every invariant catch broken or vacuous predicates.
3. Two independent encodings (declarative invariants vs. imperative reference model) fail in different ways, as the BFS run showed by catching a bug in each.
4. A small human-reviewed core: instead of auditing thousands of lines of generated tests, a human only needs to review the 43 short invariant statements, the policy switches, and a handful of manual high-level tests (plus differential checks against an independent library or real-world data where available).

## End-to-End Traceability

Even a well-tested set of invariants can leave blind spots if it is disconnected from the full specification or from the live test suite. A complete verification chain links five artifacts together:

`RFC section -> tracked requirement -> executable invariant -> live test -> known bugs`

Each link closes a different failure mode:

1. Accounting for every normative section stops quiet omissions. Reading a 150-page RFC and extracting rules for the parts you already know about makes it easy to miss obscure sections entirely. Scanning the bundled RFC text for normative keywords (`MUST`, `SHALL`, `REQUIRED`) and requiring every such section to appear in a status file, either mapped to tracked requirements or explicitly marked non-applicable with a reason (such as boilerplate terminology sections), guarantees 100% section accounting.
2. Linking requirements to invariants makes coverage measurable. Tracking each requirement's implementation status and maturity (`none`, `experimental`, `basic`, `production_grade`) alongside its backing invariant IDs prevents orphaned invariants that nobody remembers why they exist, and exposes requirements that are implemented in code without any formal check behind them.
3. Proving invariants run against live code prevents shelfware. An invariant with unit-level positive and negative examples only proves that the predicate works on synthetic data. Checking at test-collection time that every in-scope invariant is exercised by at least one live compliance test ensures the check actually runs against the production implementation.
4. Tying strict `xfail` markers to requirement maturity keeps known bugs honest. When a compliance test uncovers a real bug that is not fixed yet, marking it with a strict `xfail` documents the failure and causes CI to alert you as soon as a later change fixes it. At the same time, blocking any requirement from claiming `production_grade` maturity while a backing invariant still has an `xfail` test keeps status claims aligned with reality.

## Mechanical Gates and Semantic Review

That traceability chain works best when you split verification into two distinct layers: fast mechanical gates in CI, and focused semantic review by humans (or adversarial reviewers).

Mechanical gates are cheap, deterministic checks that run on every commit. In `ical`, linting and test collection verify verbatim RFC quotes, 100% normative section accounting, valid requirement-to-invariant links, zero unlinked invariants, live test coverage for every in-scope invariant, and the rule that `production_grade` requirements cannot rely on `xfail` tests. None of these checks require judgment, so automating them eliminates an entire class of bookkeeping drift.

What mechanical gates cannot tell you is whether a check is semantically honest. A test suite can pass every structural gate while still hiding weak verification in two places:

- The predicate checks a convenient subset of the rule rather than the whole `MUST` (for example, checking that a property is present while ignoring a required parameter constraint).
- The live test data only exercises clean happy paths instead of the messy input matrix where real bugs hide (such as empty values, timezone boundaries, or unexpected combinations of properties).

Automating the structural gates frees human reviewers from checking line numbers and cross-references by hand, so review time goes where it actually matters: auditing whether each predicate captures the full requirement and whether the test inputs really stress it.

## Running and Extending `tests/spec/`

All spec verification commands run through `./script/test` (see [CONTRIBUTING.md](../CONTRIBUTING.md) for local environment setup):

```bash
# Run the full clean-room spec, invariant, and compliance suite
./script/test tests/spec/

# Run only the invariant schema, positive/negative examples, and wire checks
./script/test tests/spec/test_invariants.py tests/spec/test_invariant_wire.py

# Run differential compliance and bounded BFS model checking against ical
./script/test tests/spec/test_ical_compliance.py

# Run only the BFS tests (store compliance and timeline half-open invariants)
./script/test tests/spec/test_ical_compliance.py tests/spec/test_invariant_timespan.py -k bfs

# Check RFC normative section accounting and requirement-to-invariant traceability (also run by ./script/lint)
./script/check-rfc-coverage --details
```

When adding new scenarios, invariants, or compliance checks, see [tests/spec/AGENTS.md](../tests/spec/AGENTS.md) for the directory architecture and bridge constraints, and [ARCHITECTURE.md](../ARCHITECTURE.md) for how `ical`'s store, parser, and recurrence layers fit together. Declarative scenarios live under `tests/spec/scenarios/`, invariant definitions under `tests/spec/invariants/`, their Python predicates under `tests/spec/checks/`, and RFC coverage status files under `docs/rfcs/status/`.
