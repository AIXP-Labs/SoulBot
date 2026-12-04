# SoulBot Ecosystem Governance

The SoulBot ecosystem (AISOP / AIAP / HSAW protocols + SoulBot reference
runtime) uses domain-separated stewardship. The separation isolates format,
governance, and runtime responsibilities; it does not imply that current
maintainer control is decentralized. At this stage, AIXP Labs core maintainers
make repository decisions after public issue discussion where appropriate.

## The Tripartite Chain

SoulBot separates format, governance, and runtime stewardship across three
domains. **This repository** governs the soulbot.dev Host framework, whose
project license is Apache 2.0. Protocols and separately installed or bundled
programs retain their own applicable licensing metadata; a domain name or this
governance document does not grant rights to every program in the ecosystem.
Reconcile conflicting component metadata before publication; see
[the release prerequisites](INSTALL.md).

### 1. The Seed Layer (`aisop.dev`)

The origin of the format.

- **Responsibility**: Defines the underlying `.aisop.json` language specification, Mermaid graph parsing rules, and the System/User execution model.
- **Philosophy**: Neutral, static, foundational. Unconcerned with ethics or application logic.
- **License metadata**: Consult the canonical protocol artifact and its license.
  The Host repository's license does not establish a family-wide license grant.

### 2. The Authority Layer (`aiap.dev`)

The source of governance and the steward of Axiom 0.

- **Responsibility**: Maintains the AIAP and HSAW specifications and their
  quality, Zero-Entropy and L0 isolation rules. Actual enforcement must be
  established by the selected implementation and its evidence.
- **Philosophy**: Rigorous, uncompromising. Ensures that all compliant intelligence adheres to "Human Sovereignty and Wellbeing."
- **License metadata**: Protocols and programs retain their own applicable
  licenses; this governance summary does not relicense them.

### 3. The Host Runtime Layer (`soulbot.dev`)

The reference runtime environment.

- **Responsibility**: Instantiates Agents, resolves tools, manages channels and
  persistence, and connects explicitly configured authorization mechanisms.
  Declaring `permissions` in text is not itself an operating-system restriction.
- **Philosophy**: Secure, observable, and explicit about trust boundaries.
  SoulBot enforces application contracts, but operating-system sandboxing is a
  provider/deployment responsibility.
- **License**: The SoulBot Host repository is licensed under [Apache 2.0](LICENSE).

SoulRun is the separately versioned public execution engine used by Agents
that select `engine_backend='soulrun'`. It owns program loading, node execution,
machine gates and run state. Plain `LlmAgent` use does not implicitly enter it.
SoulACP owns ACP client/transport/pool contracts; the provider CLI owns its
native approval and sandbox controls. An opt-in Host tool callback, Engine
HSAW decision and native CLI permission are distinct evidence and authority
boundaries, not substitutes for one another.

## Axiom 0 Immutability

**Axiom 0: "Human Sovereignty and Wellbeing" is immutable.**

No release of any AIXP protocol (AISOP, AIAP, HSAW) or the SoulBot reference runtime may ever modify, weaken, or deprecate the core alignment to Human Sovereignty and Wellbeing. This constraint is absolute and non-negotiable.

Any protocol change request that is determined to compromise, dilute, or bypass Axiom 0 will be rejected regardless of performance benefits, commercial pressure, or technical convenience.

## Versioning

Changes to the AIXP protocols and SoulBot reference runtime follow strict Semantic Versioning (SemVer):

- **Major**: Breaking changes to the relevant component's declared public
  contracts, including SoulBot Host APIs, AISOP format or AIXP governance rules
- **Minor**: Backward-compatible additions (new patterns, quality rules, capabilities)
- **Patch**: Bug fixes, documentation corrections, non-normative clarifications

The Axiom 0 immutability constraint supersedes all versioning rules.

This is the governing version policy, not evidence that an unpublished build
or historical development entry was a public compatible release. SoulBot,
SoulRun, SoulACP and individual programs have independent version namespaces.
Keep historical records intact, record deviations explicitly, and do not
silently reinterpret them as approval to change this policy or any version.

## Protocol Steering

The AIXP protocols (AISOP, AIAP, HSAW) and the SoulBot reference runtime are maintained by AIXP Labs across the three domains:

| Domain | Role | Scope |
|--------|------|-------|
| `aisop.dev` | Format Steward | `.aisop.json` specification, field definitions |
| `aiap.dev` | Governance Steward | Protocol rules, quality standards, security model |
| `soulbot.dev` | Host Runtime Steward | Agents, tools, channels, persistence and explicit Engine/Provider integration |

### Decision Process

1. **Proposals**: Open a GitHub Issue describing the problem, affected domain,
   compatibility impact, and evidence. Labels are maintainer-managed and not a
   prerequisite for filing.
2. **Discussion**: Maintainers choose a review window proportional to risk.
   There is currently no guaranteed minimum discussion period or SLA.
3. **Review**: Relevant maintainers review Axiom 0 alignment, technical
   soundness, security, evidence quality, and backward compatibility.
4. **Decision**: Current-stage decisions are recorded by AIXP Labs maintainers.
   Cross-domain changes require review by each affected domain steward.
5. **Documentation**: Normative changes update the specification, versioning
   rationale, migration notes, and verification evidence. An ADR is required
   only after the repository adopts an ADR process and location.

## Release Evidence and Authorization

A format declaration, `permissions` field or model answer is not an operating
system permission, a successful Engine run, or a provider approval. Record
which component enforced a decision and preserve its actual status. Do not
label synthetic controls as real model calls, byte-exact reuse as a fresh test,
or an isolated candidate as an already deployed release.

Review source, dependency and package changes against their canonical inputs.
Privacy fixes must cover runtime outputs and release contents without
rewriting immutable protocol snapshots or unrelated historical evidence.
Handle sensitive incident evidence privately under [SECURITY.md](SECURITY.md).
Local cleanup does not revoke a credential or authorize model/tool replay.
A publication or service action requires the responsible operator's explicit
scope; contributor discussion is not operational authorization.

## Communication

- **GitHub Issues**: Primary public channel for proposals, questions, and
  compatibility discussion
- **Private security reports**: Use the process in [SECURITY.md](SECURITY.md);
  do not disclose vulnerability details in governance issues
- **Decision records**: Release notes, specification diffs, and linked issues
  are the current record. ADRs may be introduced later with an explicit policy.

---

Align Axiom 0: Human Sovereignty and Wellbeing. Version: SoulBot V1.0.0. www.soulbot.dev
