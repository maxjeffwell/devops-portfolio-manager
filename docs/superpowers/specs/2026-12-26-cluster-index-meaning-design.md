# Cluster index: search by meaning, measured in Phoenix

Date: 2026-12-26. Status: awaiting approval.

## Intent

The cluster index (`k8s/cluster-index`, MCP tools `search`, `neighbourhood`, `more_like`)
should be "semantically intelligent" (user, 2026-12-26): a question asked in the user's
own words, about what something is for or what depends on it, returns the resources that
answer it.

Why now: the index is not used and does not answer such questions.

- Of 3,352 tool calls recorded since 2026-12-18, none went to it.
- Three plain questions tried on 2026-12-26 all missed. "Where do my AI chat traces get
  stored?" returned the AI gateway and LiteLLM, not the tracing system. "What would break
  if the object storage went down?" returned resources with "storage" in their name.
  "Which apps can people on the internet reach without logging in?" returned unrelated
  alerts.

Causes found:

1. The index knows what a resource is in Kubernetes terms, not what it is for.
2. The text that is embedded is mostly long lists of what a resource can reach. Those
   lists are nearly identical across applications, so unrelated resources look alike.
3. The optional notes file that was meant to carry plain words is empty.

This is the first of the "new uses" of Phoenix. A later step, not designed here, may let
the index answer in sentences ("ask"); the user said "potentially yes" to wanting that.

## Goals

- Every application has a short purpose statement in plain words, and every resource in
  that application carries it together with its own role.
- The embedded text is about meaning: name, purpose, role, key facts. Link lists are no
  longer embedded.
- Search quality is measured in Phoenix with its built-in evaluators, on a fixed set of
  questions, before and after each change.
- Real lookups are judged as they happen.
- The assistant actually uses the index for cluster questions.

## Non-goals

- Answering in sentences, a web page or a chat. (Later step.)
- Rewriting or expanding the question with a model at search time.
- A reranker. (The shared GPU hung on a reranking request on 2026-12-08.)
- A model-written statement for every single resource.
- Changes to cluster memory (`recall`, `remember`, `forget`).

## Anti-goals

- Private description of the cluster in this public repository. Purpose statements and
  the question set stay out of it.
- A credential value in any purpose statement, question, document or commit.
- A purpose statement that has gone stale and is shown as current without any sign.
- Every stored memory flipping to "changed" because purpose text was added.
- Unpaced load on the shared embedding GPU. Full rebuilds run in the usual small batches
  with rests, one at a time, never back to back.
- Search becoming slower: a search stays one short embedding request.

## Constraints

- The indexer and server are standard-library Python shipped as a ConfigMap on a stock
  image. No new packages in them.
- Embedding runs in batches of 8 with rests; a full rebuild takes about 22 minutes.
- `config_hash` (fingerprint.py) marks a resource as changed for cluster memory. Purpose
  and role text must not enter it, and `CONFIG_HASH_VERSION` must not change.
- Phoenix may reach only DNS and its database today.
- No Anthropic API key. Models reachable through LiteLLM: `groq-llama`, `local-llama`.
- Phoenix stays reachable from home and the tailnet only.

## Approaches

**1. A model-written purpose statement for every resource.** Most thorough; about 1,800
statements to write and keep current, many of them near-duplicates.

**2. A purpose statement per application, inherited by its parts (chosen by the user).**
About 60 to 100 statements. Each says what the application is for and what leans on it,
which is what the user's questions are about.

**3. A hand-kept glossary of the user's words.** Precise and cheap, but knows only what
was written down and goes stale quietly.

## Design

### 1. Purpose statements

- Three tiers, most specific wins: one statement per ArgoCD Application; one per
  namespace, for resources that no Application manages; and one for a single resource
  where needed. The third tier exists for things that belong to no application or
  namespace and are the hubs of dependency questions: addresses outside the cluster
  (`Endpoint`, such as the database address), `Node` and `StorageClass`.
- One or two sentences in the user's vocabulary: what it is for, the everyday words for
  it, and what depends on it.
- **Where they live:** a file in the private repository `k3s-cluster-config`, applied to
  the cluster by hand as ConfigMap `cluster-index-purposes` in namespace `cluster-index`
  (that repository is not an ArgoCD source). Not in this repository. The indexer treats
  the ConfigMap as optional, as it does the notes file.
- **Not stored as a fact:** purpose and role go into their own payload fields, outside
  `facts`, so they never enter `config_hash`. The old notes mechanism writes into `facts`
  and would flip memories to "changed"; it is left as it is (empty) and not used.
- **Inheritance:** a resource takes its own statement if it has one; otherwise that of
  the Application that manages it; otherwise that of its namespace; otherwise none.
- **Role:** one short phrase per resource, produced by code from its kind and its direct
  links, with no model: "the Service in front of it", "its nightly backup job", "the
  ExternalSecret that supplies its credentials".
- **Who writes them:** the assistant writes the first full set in a session, from the
  cluster and existing notes; the user corrects the wording. Nothing is sent to an
  outside provider for this.
- **Staleness:** each statement records what the application consisted of when it was
  written. `index_status` reports applications with no statement, applications whose
  parts have changed since, and the date of the purposes file the cluster currently has
  (it can lag behind the repository, since it is applied by hand). No alert.

### 2. What is embedded and what is shown

- **Meaning text** (new, used for the dense vector): name, kind, namespace, inherited
  purpose, role, the resource's own note, and key facts (images, ports, host names it
  serves, schedule, alert summaries). No link lists.
- **Exact-word matching** (the sparse vector) keeps using the full description, so a
  search for a name that appears only in a link still finds it.
- **What a caller sees:** purpose and role first, then facts and direct links. The four
  long reachability lists become counts; `neighbourhood` still returns them in full.
- **Rebuilds:** two paced full rebuilds, on separate occasions: one when the embedded
  text is slimmed and one when the purpose statements arrive. Each is measured before
  the next begins, so it is known which change helped. A test proves stored memories
  keep their status across both.

### 3. Measuring in Phoenix

- **Question set:** a Phoenix dataset of about 40 questions in the user's wording. Each
  has the resources a right answer must include and a category (purpose, dependency,
  exposure, where-is, naming). The assistant drafts it, starting from the three questions
  above; the user corrects it. Its source file lives in the private repository.
- **Experiment:** a script run from the workstation calls `search` for each question and
  records the results as a Phoenix experiment.
- **Evaluators:**
  - a code evaluator: is an expected resource in the top 5, and at what rank;
  - an LLM evaluator from Phoenix's gallery: is each returned resource relevant to the
    question.
- **Runs:** a baseline before any change, one after the embedded text is slimmed, one
  after the purpose statements. The three are compared in Phoenix.
- **Target:** an expected resource in the top 5 for at least 80 % of the questions. If
  the baseline already exceeds that, the target is revised upward with the user.
- **Live lookups:** project evaluators on project `claude-code`, on spans named
  `mcp__cluster-index__search` and `mcp__cluster-index__recall` (which runs the same
  search and returns live results beside memories), using the same relevance evaluator,
  every span.

### 4. What Phoenix needs

- A custom AI provider pointing at LiteLLM's OpenAI-compatible address, using the chat
  completions API and model `groq-llama`, with its own LiteLLM key that has a small daily
  spending limit.
- Network rules: Phoenix may reach LiteLLM on its port, and LiteLLM accepts it.
- Code evaluators limited to the sandboxes that run inside Phoenix
  (`PHOENIX_ALLOWED_SANDBOX_PROVIDERS` set to the in-process ones). No outside sandbox
  provider.

### 5. The assistant uses the index

A standing rule for the assistant, kept in its own memory notes (not in a shared
instruction file): for questions about what uses, reaches, depends on or is exposed by
something in the cluster, call `recall` first, as the tool's own description says, then
`search` and `neighbourhood`. This is what produces live lookups to judge. The tool
descriptions on the server are not changed.

## Calls made by the designer, not decided by the user

- The 80 % top-5 target.
- Callers see counts in place of the long reachability lists.
- Exact-word matching keeps the full description.
- Staleness is reported by `index_status` only.
- The first set of statements is written by the assistant and corrected by the user.
- Purposes and the question set live in the private repository.
- The judge gets its own limited LiteLLM key.
- Two paced rebuilds, with a measurement between them.
- A third tier of statements for single resources, stored outside `facts`.
- `recall` lookups are judged as well as `search` lookups.
- The purposes ConfigMap is applied by hand from the private repository.

## Decided by the user

- **Approach 2:** purpose statements per application, inherited by its parts.
- **The judge is `groq-llama`** (2026-12-26), through LiteLLM with its own key and a small
  daily spending limit. The relevance evaluator therefore sends questions and returned
  descriptions, purpose statements included, to Groq. The check for "expected resource in
  the top 5" runs inside Phoenix and sends nothing anywhere.

## Left to the builder

- The wording of role phrases and which facts count as key facts.
- File formats of the purposes file and the question set.
- The evaluator prompt, starting from the gallery template.
- How the purposes ConfigMap is delivered from the private repository.
- Order of work, provided the baseline experiment runs before any change to the index.
