# Practical Specification & Bounded Model Checking with LLMs

Complex stateful business logic is notoriously difficult to get right with traditional unit tests alone. Hand-written example tests (*"given input X, expect output Y"*) verify the cases a developer thought of, while real production bugs tend to hide in **unexpected 3- or 4-step sequences** across ambiguous edge cases.

Historically, **formal verification**—mathematically proving that a system obeys correctness laws across *all* combinations—was practical only for avionics or operating system kernels because writing formal specifications and proofs required years of specialist effort. With modern LLMs, however, a practical middle ground is now accessible to everyday engineering teams:

1. Extract grounded rules and explicit policy choices from authoritative specifications.
2. Express **small, human-auditable laws (invariants)** about what must *always* be true.
3. Build a tiny **clean-room reference model** of the state machine.
4. Use **bounded model checking (BFS)** and stateful testing to systematically search for the shortest sequence that breaks a law.
5. **Differentially test** the real production implementation against that verified model.

This guide walks through how this approach applies to `ical`’s recurring-event store, and shows how the same pattern generalizes to other software domains—such as an **e-commerce storefront** or a **user content / permissions platform**.

---

## Context: Why Recurring Calendar Editing Is Surprisingly Hard

Before diving into the pipeline, it helps to see *why* `ical`’s recurring-event store benefits from stateful verification—even if you are not familiar with this codebase or with iCalendar (RFC 5545).

Everyone uses recurring meetings, so they *sound* simple. Under the hood, a recurring calendar series is a subtle state machine:

- A repeating meeting is **not** stored as 52 separate rows. It is stored as **one master rule** (*"every Monday at 9:00 AM for 4 weeks"*), plus optional **extra dates** (`RDATE`), **excluded dates** (`EXDATE`), and **single-instance overrides** (*"move just next Tuesday’s meeting to 3:00 PM"*).
- Users can edit a **single occurrence**, **all occurrences**, or **"this and all following occurrences"**—which requires truncating the original series and splitting off a new series from that point forward.
- Those edits can be chained in arbitrary orders: move an occurrence earlier, delete another, split the series across a Daylight Saving Time transition, then reschedule the whole series.
- Worse, the official RFC 5545 specification spans hundreds of pages and leaves several client-editing edge cases **underspecified**, so real calendar apps make different choices.

A handful of example unit tests will never cover all the multi-step interactions between these features. That is the exact same class of problem enterprises hit in **billing/refunds**, **access control**, **inventory reservations**, and **workflow engines**.

---

## The 6-Step Verification Pipeline

Below is the step-by-step workflow used in `ical`, paired at every step with an **E-Commerce Storefront** example (cart, promo codes, checkout, and partial refunds).

### Step 1: Ground Every Rule in an Authoritative Source

LLMs are very effective at reading dense specifications and extracting rules, *provided* you mechanically prevent hallucination. Every extracted rule should cite verbatim quotes and exact section/line locations from the source document, verified automatically by a test script.

- **Calendar (`ical`):** Every rule cites exact byte-for-byte line ranges from the bundled RFC texts (RFC 5545, RFC 5546, RFC 8984, RFC 9253)—for example, that excluded dates (`EXDATE`) always take precedence over recurring rules (`RRULE`) and extra dates (`RDATE`).
- **Enterprise Storefront:** Every rule cites exact sections of Finance policy, PRDs, and payment gateway docs—for example: *"A captured payment may be partially refunded multiple times, but cumulative refunds MUST NOT exceed the captured amount (Payment Gateway Spec §Refunds)."*

### Step 2: Turn Spec Ambiguities into Explicit Policy Modes

Real specifications always have gray areas where reasonable implementations disagree. Instead of letting an engineer—or an LLM—silently guess, isolate each ambiguity as a **named configuration switch** with documented options and trade-offs.

- **Calendar (`ical`):** *"When editing a single occurrence of a recurring series, do we only write an override component (`RECURRENCE-ID`), or also add an `EXDATE` to the master?"* → Modeled as an explicit two-option policy (`RFC_OVERRIDE_ONLY` vs. `LEGACY_DUAL_EXDATE`).
- **Enterprise Storefront:** *"A customer buys two $30 items with a '$10 off orders over $50' promo (paying $50), then refunds one item. How much is refunded?"*
  - `PRORATE_DISCOUNT`: refund $25 (proportional share of the $10 promo).
  - `CLAWBACK_BELOW_MINIMUM`: refund $20 (order dropped below $50, so the $10 promo is clawed back).

**Enterprise payoff:** Product, Finance, and Engineering can review and sign off on a 1-page list of policy switches *before* writing production code.

### Step 3: Write Small, Universal Laws (Invariants)

In traditional unit tests, you manually compute the exact expected output for every test case. In invariant-based verification, you instead write **universal laws** that must hold on every state and across every operation:

- **State invariants:** properties that must be true of any valid snapshot.
- **Transition invariants (frame conditions):** properties relating `(before, operation, after)`.

To prevent vacuous checks (e.g., a broken predicate that always passes), pair every invariant with **positive examples** (must pass) and **negative examples** (must fail).

- **Calendar (`ical`):**
  - *State:* Every `(UID, RECURRENCE-ID)` pair is unique; `COUNT` and `UNTIL` are never both set on an `RRULE`.
  - *Transition (Frame Condition):* Editing *"this and future"* from date `T` onward must never add, remove, or modify any occurrence strictly before `T`.
  - *Transition (Atomicity):* A rejected operation leaves the calendar 100% unchanged.
- **Enterprise Storefront:**
  - *State (Conservation of Money):* `0 <= sum(refunds) <= captured_amount` and `reserved_inventory >= 0`.
  - *Transition (Idempotency):* Replaying `checkout(idempotency_key)` twice never double-charges or double-decrements inventory.
  - *Transition (Atomicity):* A failed payment capture leaves cart items, promo usage counts, and inventory untouched.
  - *Transition (Frame Condition):* Refunding Item A never alters Item B’s fulfillment status or another customer’s order.

**Why this works:** Declarative invariants are typically 15–30 lines of clear logic—small enough for a human to audit directly against the spec—and act as a lever to check thousands of lines of complex imperative code.

### Step 4: Build a Tiny Clean-Room Reference Model

Implement the rules in a small, standalone, in-memory model with **zero** production dependencies (no database, no HTTP layer, no serialization framework, no imports from production code).

- **Calendar (`ical`):** A standalone in-memory `ReferenceStore` (~400 lines of Python, zero imports from `ical`) parameterized by the explicit policy modes.
- **Enterprise Storefront:** A ~300-line in-memory model of `Inventory`, `Cart`, `Order`, `Payment`, and `Refund`.

Because it is clean-room and in-memory, it cannot share implementation bugs with production and can execute thousands of transitions per second.

### Step 5: Exhaustively Explore Short Sequences (Bounded Model Checking)

Random testing is great for long sequences, but can run thousands of seeds and still miss a specific 3-step corner case. **Bounded model checking (BFS)** complements random testing by treating the store as a directed graph:

- **Nodes** = states (a calendar snapshot, or a store snapshot).
- **Edges** = legal operations (`edit`, `delete`, `split`, or `apply_promo`, `checkout`, `partial_refund`).
- **Safety checks** = your invariants checked on every node and edge.

A BFS model checker uses four simple ingredients:
1. **A FIFO queue (Breadth-First Search):** Explores *all* 1-step sequences before *any* 2-step sequences, and all 2-step before 3-step. The first failure it finds is guaranteed to be a **minimal-length counterexample**.
2. **A small, boundary-crossing action alphabet:** Instead of trying infinite strings or dates, enumerate representative moves for every item currently in the state (e.g., shifting an occurrence across a neighbor’s slot, splitting, deleting).
3. **State deduplication (`seen` set):** Strips irrelevant fields (like `dtstamp`/`last_modified` timestamps) and canonicalizes the state so equivalent paths merge instead of blowing up exponentially.
4. **Small bounds (the *Small Scope Hypothesis*):** Most stateful logic bugs already manifest on tiny instances—3 occurrences or a 2-item cart, up to depth 3–4.

#### What BFS Caught Immediately

- **Calendar (`ical`):** Running a ~150-line Python BFS checker against `ReferenceStore` and the invariants uncovered **two real bugs in under 90 seconds**:
  1. **An oracle bug (depth 1):** On a series with `COUNT=3` (May 1–3) plus a trailing `RDATE` on May 5, splitting *"this and future"* on May 5 replaced `COUNT=3` with `UNTIL` just before May 5—accidentally extending the rule across the gap and **inventing a phantom May 4 occurrence**. The declarative invariants immediately flagged the phantom prior occurrence without needing a hardcoded expected output.
  2. **An invariant bug (depth 3):** Editing occurrence 1 (+26h), editing occurrence 3 (-22h), and then shifting the whole series (+2 days under `SHIFT_WITH_SERIES`) moved Override 1 onto Override 3’s *old* `RECURRENCE-ID`. The invariant’s before/after pairing matched by `(UID, RECURRENCE-ID)` and mistakenly compared two different overrides.
- **Enterprise Storefront:** BFS on a 2-item cart with a $10 promo automatically finds a 4-step violation:
  1. `apply_promo($10 off $50)`
  2. `checkout(Item1=$30, Item2=$30 → captured=$50)`
  3. `partial_refund(Item1)` → refunds $30
  4. `partial_refund(Item2)` → refunds $30 → **`sum(refunds)=$60 > captured=$50` violates `I-ORD-001`.**

Notice the crucial triage step: **every failure forces a clean decision**—is the bug in the *implementation*, in the *invariant*, or in the *action generator*? Because BFS returns the shortest concrete trace, triaging takes seconds.

### Step 6: Differentially Test Production Against the Verified Model

Once the reference model and invariants agree across scenarios, BFS, and random walks, wrap the **real production code** behind the same minimal store adapter and replay the exact same suite against **both** the reference model and production:

- **Calendar (`ical`):** Plug `ical.store.EventStore` into the invariant harness alongside `ReferenceStore` to surface bugs in the real library.
- **Enterprise Storefront:** Wrap the real checkout/order service (against a local test DB and stubbed payment gateway) behind the same adapter to catch rounding drift, missing DB rollbacks, broken idempotency keys, and stale cache state.

---

## Another Enterprise Parallel: User Content & Permissions

The same pattern applies directly to collaboration, social, and document-sharing apps:

| Step | User Content / Permissions Example |
| :--- | :--- |
| **Authoritative Spec** | Access-control policy, sharing rules, GDPR deletion requirements |
| **Policy Modes** | *"When a parent folder is unshared, do direct shares on child docs survive (`KEEP_DIRECT`) or get revoked (`CASCADE_REVOKE`)?"* |
| **Invariants** | **State:** A revoked or blocked user never appears in `effective_readers(doc)` or search results. **Transition:** Editing Doc A never alters permissions on Doc B; a failed ACL update leaves permissions unchanged. |
| **BFS Action Alphabet** | `create_doc`, `share`, `revoke`, `move_folder`, `transfer_owner`, `soft_delete`, `restore`, `block_user` on 2 users + 2 folders + 1 doc |
| **Classic Bug BFS Finds** | `share(folder, Bob) → move_doc_out → revoke(folder, Bob) → restore_version` accidentally restores Bob’s read access via a stale inherited ACL or share link. |

---

## Where This Fits on the Formal Methods Spectrum

It helps to be precise about terminology and tool choice:

| Approach | Tools | What It Guarantees | Best Used For |
| :--- | :--- | :--- | :--- |
| **Property-Based Testing / Fuzzing** | Hypothesis, OSS-Fuzz, Atheris | Samples many random/mutated inputs; finds bugs and shrinks reproducers | Deep random sequences (depth 12–50+), **stateless parsing** (round-trip `parse(encode(x)) == x`, line-folding invariance, crash freedom) |
| **Bounded Model Checking** | TLA+ (TLC), Quint, Alloy, Python BFS | Exhaustively proves invariants hold for **all** combinations within finite bounds | Multi-step **state machines** (recurring edits, checkout/refunds, ACLs, concurrency protocols) |
| **Deductive Verification** | Lean 4, Rocq, Verus, Dafny | Unbounded mathematical proofs over *all* inputs checked by a proof kernel | Security-critical kernels, parsers, compilers, and cryptographic primitives |

**Python BFS vs. TLA+ / Quint:**
- **TLA+ / Quint** excel when designing distributed or concurrent protocols *before* writing code (millions of states/sec, deep interleavings, liveness properties like *"all replicas eventually converge"*).
- **In-language BFS (e.g., Python)** excels when bugs depend on rich domain semantics (like `RRULE`s, DST transitions, or decimal tax rounding) and you want **zero translation drift** between the checked model and the production test harness.

---

## Why This Isn’t an LLM “House of Cards”

A healthy skepticism when using LLMs to generate specs, invariants, and reference models is: *"What if the LLM just made consistent mistakes across all of them?"*

Four structural anchors prevent that:

1. **Mechanical source grounding:** Automated citation checks verify every quoted clause byte-for-byte against the authoritative spec.
2. **Anti-vacuity tests:** Positive and negative examples on every invariant prevent trivially passing checks.
3. **Declarative vs. operational triangulation:** Even when LLMs author both the invariants (*what must stay true*) and the reference model (*how to mutate state*), those two encodings fail in different ways—as BFS demonstrated by catching bugs in both.
4. **A tiny human-audited Trusted Computing Base (TCB):** Humans do not need to audit 10,000 lines of generated tests. They only need to audit the ~25 short invariant statements, the handful of policy switches, and a small set of manual high-level tests (plus, where possible, differential checks against an independent third-party library or real-world production data).

---

## Practical Advice for Enterprise Adoption

Do not apply this to an entire application (UI components, simple CRUD endpoints, or glue code). Target the **5–10% of code that is stateful, high-stakes, and expensive when wrong**:

- Billing, ledgers, partial refunds, promo codes, and subscriptions
- Authorization, sharing hierarchies, and multi-tenant isolation
- Inventory reservations, scheduling, bookings, and rate-limit quotas
- Multi-step approval workflows and offline sync / conflict resolution

In those domains, pairing LLM-authored declarative invariants with bounded model checking and differential testing delivers disproportionate reliability for a fraction of the cost of traditional formal methods.
