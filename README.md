# OSBench

A public, side-by-side demo of how the shape of operational data changes an AI agent's work. A visitor picks a prepared business question; the same question goes to two agents at once, one reading the source systems directly and one reading a consolidated, continuously updated state layer. The page streams each agent's queries and return sizes, then compares correctness, tokens, latency and the ratio between the two.

Status: design stage. The plan and design are in [docs/PLAN.md](docs/PLAN.md).

- **Phase 1:** one industry dataset (banking, six source systems), prepared questions about one customer or many, and two agents: direct sources and Tapstate consolidated state.
- **Phase 2:** more agents (optimized direct sources, consolidated but not pre-joined, nightly warehouse) and two more industries: hospitality and retail.

The demo will run at osbench.tapstate.com, with Claude on AWS Bedrock.

The question set and measured results build on [agent-state-bench](https://github.com/tapstate/agent-state-bench), which in turn uses the agent harness of [DAB, the Data Agent Benchmark](https://github.com/ucbepic/DataAgentBench) from UC Berkeley's EPIC Data Lab and Hasura PromptQL.
