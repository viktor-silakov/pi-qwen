# Context strategies and limits

[SKILL.state](https://arxiv.org/pdf/2608.26263) separates stable instructions,
mutable procedure state, and a recent observation. A general coding session
has less predictable transitions than a defined procedure. An experimental
projection should preserve the original user requests, use actual tool
outcomes for evidence, carry pending work across steps, and give the model
a way to inspect files again. A successful write is evidence of a change,
not evidence that tests passed. Pi's persisted transcript should remain intact.

[The Complexity Trap](https://arxiv.org/abs/2508.21433) compares masking older
observations with model-generated summaries. A deterministic mask is a useful
control because it adds no inference calls. Measure both token volume and
wall time. Replacing the prompt prefix can lose cached input even as total
tokens fall. Keep tool-call/result pairs valid and never suppress a current
failure or invent a result.

[MemGPT](https://arxiv.org/abs/2310.08560) motivates separating active context
from a larger store. Retrieval should use only prior events in the current
session and must not override a newer edit or user requirement. Evaluate
retrieval separately from phase summaries. [Anthropic's context engineering
notes](https://www.anthropic.com/engineering/effective-context-engineering-for-ai-agents)
also discuss compaction, notes and delegated work. The results here concern
local inference, not a claim that these papers' results transfer to this setup.

## Claude Code compatibility

The local Pi extension changes messages before inference. It cannot assume the
same control over Claude Code's internal prompt. A portable integration could
share a project-local progress file through documented tools and run the
unmodified client with its normal sign-in. Keep subscription credentials in
the official client. Do not extract OAuth tokens or forward subscription
requests through this harness. For a separate application use supported API
authentication and review [Anthropic's authentication and credential
rules](https://code.claude.com/docs/en/legal-and-compliance) before deployment.
No paid API call or subscription token is required by this benchmark.
