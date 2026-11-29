export default function Methods() {
  return (
    <main className="prose">
      <h1>Methods</h1>
      <p className="quiet">How the demo runs, how answers are scored, and where the data comes from.</p>

      <div className="note">
        <b>What consolidation doesn't do.</b> On questions that touch one system, both agents use about the same tokens. On
        questions about one customer across several systems, the gap is only 1.5–2.3x. The large gaps (up to 6.4x) come from
        questions about many customers at once. In an earlier test where each source system had a clean lookup API, direct
        access was close to consolidated. The demo shows ties as ties.
      </div>

      <h2>The two setups</h2>
      <table>
        <thead><tr><th></th><th>Direct sources</th><th>Tapstate</th></tr></thead>
        <tbody>
          <tr><td>Data</td><td>Six databases (Postgres, SQLite, DuckDB, MongoDB), each writing customer and account keys in its own format</td>
            <td>One MongoDB collection with one document per customer, built and kept current from the same six sources by change data capture</td></tr>
          <tr><td>Description given to the agent</td><td>Each source's tables, no join hints</td><td>The collection's fields and guarantees, no per-question hints</td></tr>
          <tr><td>Same in both</td><td colSpan={2}>Model (the one you pick, on AWS Bedrock), system prompt, tools (query a database, list tables, run
            Python, submit an answer), and limits of 20 turns, 200,000 tokens or 120 seconds per agent</td></tr>
        </tbody>
      </table>

      <h2>Scoring</h2>
      <table>
        <thead><tr><th>Measure</th><th>Definition</th></tr></thead>
        <tbody>
          <tr><td>Correct</td><td>The answer matches the expected answer for the bank's data. An agent that stops without submitting
            its answer is scored on its final message, and the verdict says so. No answer at all counts as wrong.</td></tr>
          <tr><td>Tokens</td><td>Input, cache read, cache write and output tokens over the whole run, as Bedrock reports them</td></tr>
          <tr><td>Latency</td><td>Seconds from start to the agent's last step</td></tr>
          <tr><td>Winner</td><td>A correct answer beats a wrong one. If both are correct, fewer tokens wins when the ratio is 1.2x or more;
            otherwise it is a tie. If both are wrong, there is no winner.</td></tr>
        </tbody>
      </table>
      <p className="quiet">
        One live run can vary. Where five recorded runs of the same question exist with the same model, the verdict also shows
        their median ratio. The recorded medians on the home page were made with Claude Opus 5.5 through the agent-state-bench
        harness; the live demo uses its own system prompt, so its token counts are close to, but not the same as, those
        recordings.
      </p>

      <h2>Fixed data, for now</h2>
      <p>
        Both agents read the same fixed snapshot of the bank. Tapstate's copy is built from the six systems by change data
        capture, and it matches them, so with two agents, live source changes would not change who is right or the token gap.
        Live changes matter once a third agent reads a nightly warehouse, because that is when stale answers appear. A
        generator of business events (transactions, card freezes, mandate changes, loan payments) arrives with that agent.
      </p>

      <h2>Live runs and recordings</h2>
      <p>
        Live runs share a daily budget of $30 of model use, and each visitor gets a few live runs a day. When either runs out,
        or when every slot is busy, the demo plays a recorded run of the same question instead, labelled as recorded with the
        model and date it was made.
      </p>

      <h2>Data and provenance</h2>
      <p>
        The bank data is synthetic, from NPCI's tau-indian-banking dataset, split into six systems. The questions and expected
        answers come from the <a href="https://github.com/tapstate/agent-state-bench">agent-state-bench</a> project, which uses
        the agent harness of <a href="https://github.com/ucbepic/DataAgentBench">DAB, the Data Agent Benchmark</a> from UC
        Berkeley's EPIC Data Lab and Hasura PromptQL.
      </p>

      <h2>Who built this</h2>
      <p>
        OSBench is built by the Tapstate team, who also make the consolidated setup shown here. The code is open source under
        Apache 2.0 at <a href="https://github.com/tapstate/osbench">github.com/tapstate/osbench</a>, and anyone can rerun the
        comparison.
      </p>
    </main>
  );
}
