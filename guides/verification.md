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

This guide walks through how that workflow applies to `ical`'s recurring-event store, alongside parallel examples from an e-commerce storefront and a user-content permissions system to show how it transfers to other domains. It also places this approach alongside fuzzers, compiler/binary-level proofs, and dedicated model checkers so you can tell which tool fits which problem.

## Why Recurring Calendar Editing Is Hard

You do not need to know `ical` or RFC 5545 to follow the problem. Everyone uses recurring meetings, so they look simple on the surface, but the underlying state machine has a lot of sharp edges:

- A repeating meeting is not stored as 52 separate rows. It is stored as one master rule ("every Monday at 9:00 AM for 4 weeks"), plus optional extra dates (`RDATE`), excluded dates (`EXDATE`), and single-instance overrides ("move just next Tuesday's meeting to 3:00 PM").
- Users can edit a single occurrence, the whole series, or "this and all following occurrences" (which truncates the original series and splits off a new one from that point forward).
- Those edits can happen in any order: move one occurrence earlier, delete another, split the series across a Daylight Saving Time transition, then reschedule the whole series.
- RFC 5545 is hundreds of pages long and leaves several client-editing behaviors underspecified, so calendar apps do not all agree on the edge cases.

Writing more example unit tests helps, but it is easy to miss multi-step interactions. The same pattern shows up in billing and refunds, access control, inventory reservations, and approval workflows.

## The Verification Pipeline

Below are the six steps used in `ical`, paired with an e-commerce storefront example (cart, promo codes, checkout, and partial refunds).

### 1. Ground Rules in an Authoritative Source

LLMs are good at reading long specifications and pulling out rules, as long as you keep the scope small and verify that they are not inventing requirements. Breaking a large spec into small, self-contained rule chunks avoids asking an LLM to one-shot or reason over the entire document at once, which is where misquotes and subtle omissions creep in. Each extracted rule should carry verbatim quotes and exact section/line references back to the source document, checked automatically in CI.

- **Calendar (`ical`):** Every rule in `tests/spec/rules/` extracts one focused requirement and cites exact line ranges from bundled copies of RFC 5545, RFC 5546, RFC 8984, and RFC 9253 (for example, that `EXDATE` always takes precedence over `RRULE` and `RDATE`). A test verifies the quoted text byte-for-byte.
- **Storefront:** Rules are split into small chunks citing specific sections of finance policy, PRDs, and payment gateway docs (for example, "a captured payment may be partially refunded multiple times, but cumulative refunds must not exceed the captured amount").

### 2. Turn Spec Ambiguities into Explicit Policy Modes

Every real spec has gray areas where two reasonable implementations will behave differently. Rather than letting an engineer or an LLM guess silently, pull each ambiguity out into a named configuration enum with documented options.

- **Calendar (`ical`):** When a single occurrence is edited, should the store only create an override component (`RECURRENCE-ID`), or also add an `EXDATE` to the master? In `tests/spec/modes/`, this is an explicit two-option switch (`RFC_OVERRIDE_ONLY` vs. `LEGACY_DUAL_EXDATE`).
- **Storefront:** A customer buys two $30 items with a "$10 off orders over $50" promo (paying $50), then refunds one item. Should the refund be $25 (`PRORATE_DISCOUNT`, splitting the $10 discount proportionally) or $20 (`CLAWBACK_BELOW_MINIMUM`, clawing back the promo because the order dropped below $50)?

Making those choices explicit gives product, finance, and engineering a short list of concrete decisions to sign off on before implementation.

### 3. Write Small, Universal Invariants

In example-based tests, you compute the expected output by hand for each test case. With invariants, you instead state general rules that must hold on every state and across every transition:

- **State invariants** check a single end state (valid component structure, unique IDs, non-negative balances).
- **Transition invariants** check `(before, operation, after)` for properties like idempotency, failure atomicity, and scope/frame rules (making sure an edit only modifies what it was supposed to touch).

To keep an invariant from passing trivially because of a bug in the check itself, pair each one with positive examples (must pass) and negative examples (must fail).

- **Calendar (`ical`):**
  - *State:* Every `(UID, RECURRENCE-ID)` pair is unique; `COUNT` and `UNTIL` are never both set on an `RRULE`.
  - *Transition:* Editing "this and future" from date `T` onward must not add, remove, or change any occurrence strictly before `T`.
  - *Transition:* A rejected operation leaves the calendar unchanged.
- **Storefront:**
  - *State:* `0 <= sum(refunds) <= captured_amount` and `reserved_inventory >= 0`.
  - *Transition:* Replaying `checkout(idempotency_key)` twice produces the same state as calling it once.
  - *Transition:* A failed payment capture leaves cart items, promo usage, and inventory unchanged.
  - *Transition:* Refunding Item A never changes Item B's fulfillment status or another customer's order.

Each invariant is usually 15 to 30 lines of straightforward code. That is small enough for a human to read and audit directly against the spec, while still checking much larger imperative code.

### 4. Build a Clean-Room In-Memory Reference Model

Next, implement the rules in a small, standalone in-memory model with no production dependencies (no database, no HTTP layer, no serialization framework, and no imports from production code).

- **Calendar (`ical`):** `ReferenceStore` in `tests/spec/` is a standalone Python implementation parameterized by the policy modes, with zero imports from `ical`.
- **Storefront:** A ~300-line in-memory model of `Inventory`, `Cart`, `Order`, `Payment`, and `Refund`.

Keeping it clean-room means it cannot inherit bugs from the production codebase, and keeping it in memory makes it fast enough to run thousands of transitions per second.

### 5. Explore Short Sequences with Bounded Model Checking

Random stateful testing is useful for long traces, but it can run thousands of seeds and still miss a specific three-step sequence. Bounded model checking complements random testing by treating the store as a directed graph:

- **Nodes** are store states.
- **Edges** are legal operations (`edit`, `delete`, `split`, or `apply_promo`, `checkout`, `partial_refund`).
- **Checks** are your invariants evaluated on every node and edge.

A breadth-first search (BFS) checker needs four pieces:

1. **A FIFO queue:** Explores all 1-step sequences before any 2-step sequences, and all 2-step before 3-step. The first violation it hits is a shortest possible counterexample.
2. **A small action alphabet:** For each item in the current state, generate a handful of representative moves that cross boundaries (for example, shifting an occurrence past a neighbor's slot, splitting, or deleting).
3. **State deduplication (`seen` set):** Keep meaningful domain fields (like event start dates, summaries, `RRULE`s, and `EXDATE`s), but strip incidental metadata that changes on every step (like `dtstamp`, `last_modified`, and `created`) and sort the component list so `[Event A, Event B]` and `[Event B, Event A]` produce the same key. Otherwise, two paths that reach the exact same calendar at different wall-clock steps look like different states and the search tree blows up.
4. **Small bounds:** Most logic bugs already show up on tiny instances (3 occurrences or a 2-item cart, up to depth 3 or 4).

Running a small BFS check against `ical`'s `ReferenceStore` and invariants turned up two real issues in under 90 seconds:

1. **An oracle bug (depth 1):** On a series with `COUNT=3` (May 1-3) plus an `RDATE` on May 5, splitting "this and future" on May 5 replaced `COUNT=3` with an `UNTIL` just before May 5. That extended the `RRULE` across the gap and created a phantom May 4 occurrence. The declarative invariants caught it without any hardcoded expected timeline.
2. **An invariant bug (depth 3):** Moving occurrence 1 forward (+26h), moving occurrence 3 backward (-22h), and then shifting the whole series (+2 days under `SHIFT_WITH_SERIES`) moved Override 1 onto Override 3's old `RECURRENCE-ID`. The invariant paired before/after overrides by `(UID, RECURRENCE-ID)` and mistakenly compared two different overrides.

In the storefront example, BFS on a 2-item cart with a $10 promo finds a 4-step bug the same way: `apply_promo($10 off $50)` -> `checkout($60 -> $50)` -> `partial_refund(Item 1, $30)` -> `partial_refund(Item 2, $30)`, tripping `sum(refunds) <= captured_amount`.

This illustrates a key benefit of the approach: it finds bugs on **either** side (the model or the invariant). Because BFS hands back a minimal 1-to-3-step trace, and each invariant is a small check on either the end state or the transition, it usually takes only a minute to inspect the failing invariant and decide whether the model, the invariant, or the action generator is wrong.

### 6. Differentially Test Production Against the Verified Model

Once the reference model and invariants agree across scenarios, BFS, and random walks, plug the real implementation into the same harness behind a thin adapter and run both side by side:

- **Calendar (`ical`):** Run `ical.store.EventStore` through the same invariant harness and compare its results against `ReferenceStore`.
- **Storefront:** Run the real checkout/order service (against a local test DB and stubbed payment gateway) alongside the reference model to catch rounding bugs, missing rollbacks, broken idempotency, and stale cache state.

## Another Domain Example: User Content and Permissions

The same structure works for collaboration, social, and document-sharing systems:

| Step | User Content / Permissions Example |
| :--- | :--- |
| **Authoritative Spec** | Access-control policy, sharing rules, GDPR deletion requirements |
| **Policy Modes** | When a parent folder is unshared, do direct shares on child docs survive (`KEEP_DIRECT`) or get revoked (`CASCADE_REVOKE`)? |
| **Invariants** | *State:* A revoked or blocked user never appears in `effective_readers(doc)` or search results. *Transition:* Editing Doc A never changes permissions on Doc B; a failed ACL update leaves permissions unchanged. |
| **BFS Action Alphabet** | `create_doc`, `share`, `revoke`, `move_folder`, `transfer_owner`, `soft_delete`, `restore`, `block_user` on 2 users, 2 folders, and 1 doc |
| **Typical Bug Found** | `share(folder, Bob)` -> `move_doc_out` -> `revoke(folder, Bob)` -> `restore_version` leaves Bob with read access through a stale inherited ACL or share link. |

## How This Relates to Fuzzers, Compilers, and Formal Verification

Articles about "formal verification" often talk about very different tools, from coverage-guided fuzzers to machine-checked assembly proofs. It helps to place them on a spectrum by how much of the input space they cover:

| Level | Tools | What It Gives You | Best Fit |
| :--- | :--- | :--- | :--- |
| **Fuzzing & Property-Based Testing** | OSS-Fuzz, Atheris, Hypothesis | Samples random or coverage-guided inputs and shrinks failing cases | Stateless parsers and encoders (round-trip `parse(encode(x)) == x`, line-folding invariance, crash freedom) and longer random stateful traces (depth 12-50+) |
| **Bounded Model Checking** | TLA+ (TLC), Quint, Alloy, Python BFS | Exhaustively checks every combination within finite bounds | Multi-step state machines (recurring edits, checkout/refunds, ACLs, distributed protocols) |
| **Deductive Formal Verification** | Lean 4, Rocq, Verus, Dafny | Unbounded mathematical proofs over all inputs, checked by a proof kernel | Compilers, OS kernels, C/C++ memory safety at the binary/ISA level (e.g., proving an OSS-Fuzz target can never crash), cryptography |

Each level targets a different kind of bug:

- **Fuzzers** (like OSS-Fuzz) throw millions of mutated byte streams at an entry point to catch crashes, parser hangs, and assertion failures. For `ical`'s `.ics` parser, fuzzing and Hypothesis round-trip tests are a much better fit than BFS because parsing is stateless.
- **Deductive provers** (like Rocq or Verus) prove universal theorems over compiled binaries or verified source code (for example, proving that a C library compiled to RISC-V can never trigger a memory-safety crash for any input under 64 MB). That is overkill for Python application logic, where the bugs are business-rule contradictions rather than buffer overflows.
- **Bounded model checking** sits in the middle. Dedicated tools like TLA+ (TLC) and Quint shine when designing concurrent or distributed protocols before writing code, where you need millions of states per second or liveness checks ("all replicas eventually converge"). Running BFS directly in Python is slower, but avoids maintaining a second copy of domain logic like `RRULE` expansion, DST rules, or tax rounding, and plugs straight into the production test harness.

## How to Know Which Systems Should Use This

This workflow is not worth the overhead for UI code, simple CRUD endpoints, or glue code. A quick heuristic for whether a subsystem is a good candidate:

1. **Multi-step state:** Operations mutate shared state over time, and the order of operations changes the outcome.
2. **Rich interactions:** Features interact in non-obvious ways (like `RRULE` + `RDATE` + `EXDATE` + `THIS_AND_FUTURE`, or promo codes + partial refunds + tax).
3. **Ambiguous or dense specs:** Requirements live in long RFCs, PRDs, or compliance policies with edge cases that teams routinely interpret differently.
4. **High cost of silent bugs:** Wrong state (lost calendar events, over-refunded orders, leaked document permissions) is much worse than a loud crash.

In most enterprises, that describes the critical 5-10% of the codebase:

- Billing, ledgers, partial refunds, promo codes, and subscriptions
- Authorization, sharing hierarchies, and multi-tenant isolation
- Inventory reservations, scheduling, bookings, and quotas
- Multi-step approval workflows and offline sync or conflict resolution

## Avoiding an LLM "House of Cards"

If an LLM helps write the rules, invariants, and reference model, the obvious risk is that it makes the same mistake in all three and everything passes anyway. A few mechanical checks keep that in check:

1. **Traceable, small rule statements** tie each requirement back to a specific section of the source spec rather than asking an LLM to summarize a massive document from memory (and for static text specs like RFCs, you can even verify the quoted excerpts byte-for-byte in CI).
2. **Positive and negative examples** on every invariant catch broken or vacuous predicates.
3. **Two independent encodings** (declarative invariants vs. imperative reference model) fail in different ways, as the BFS run showed by catching a bug in each.
4. **A small human-reviewed core:** Instead of auditing thousands of lines of generated tests, a human only needs to review the ~25 short invariant statements, the policy switches, and a handful of manual high-level tests (plus differential checks against an independent library or real-world data where available).
