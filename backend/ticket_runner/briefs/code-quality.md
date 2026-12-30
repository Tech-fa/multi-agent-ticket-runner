## Code quality

These rules are for the code you write and the code you review, in every project. The project's own skills and
`AGENTS.md` win where they say something else. Then follow the code that is already there.

### Reuse before you write

- Before you add a function, class, component, hook, query, constant, type or script, search the repository for one
  that already does it. Search by what it does, not only by the name you would give it: try other words for it, the
  data it handles, an error text or a table name (`rg -n "<word>"`). Look in the shared folders (`utils`, `lib`,
  `common`, `services`, `components`) and at how the nearest similar feature does it.
- Found one that fits: use it. Found one that nearly fits: extend it when the new case is the same idea, and check
  every place that calls it. Do not copy it and change a line.
- Then look in the language's standard library and the packages the project already has. Add a new package only when
  the ticket needs it and nothing there does the job.
- Each rule, limit, default, text format or calculation has one home. When you would have to change two places to
  change one rule, make one the source and let the other use it.

### Do not share too early

- Share code because it is the same rule and changes for the same reason, not because it looks alike. Two checks that
  happen to match today, for different things, stay apart.
- Two short similar pieces can stay. At the third, or as soon as copies could drift and cause a bug, share them.
- When a shared function needs a flag or a special case for each caller, it is the wrong abstraction: split it.
- Build for what the ticket needs now. No options, layers, settings or extension points that nothing uses.

### Easy to maintain

- One function does one thing, and its name says what. Prefer a clear name and plain code to a comment. A comment
  says why, not what.
- Put code where someone would look for it, in the layer that already does that work. Follow the project's names,
  structure and way of handling errors, even if you would choose others.
- Keep business rules apart from input and output (HTTP, database, files, screen).
- Handle errors where something can be done about them. Do not swallow one, and say what failed and with what.
- Remove what your change makes unused: code, imports, settings, documentation. Leave no commented-out code.
- Keep the change small and about the ticket. A larger clean-up is a separate ticket: propose it.

### Easy to test

- New behaviour has a test in the same pull request. A fixed bug has a test that fails without the fix.
- Test what a caller can see, through the public way in, not private steps or the order of internal calls. Use the
  real thing when it is fast and reliable, and a fake at the edges (network, clock, payments).
- Pass in what makes code hard to test (the time, randomness, a client) instead of reaching for it inside. A test
  must pass on any day, on any machine, in any order.
- One behaviour per test, named after it, without loops or conditions. Some repetition in tests is fine when each
  one reads on its own. Use the fixtures and helpers the tests already have.
- Never weaken, skip or delete a test to make it pass.

### Holds up as it grows

- No query or network call for each item of a list: fetch them together.
- Lists that can grow have a limit or pages. Ask only for the rows and fields you use, and add an index for a new
  lookup on a large table.
- Every call to another service has a time limit. Retries are few, wait longer each time, and are safe to repeat.
- State that must last or be shared lives in the database, not in one process's memory. Think of two requests, or two
  workers, doing this at the same moment.
- Do slow work in the project's background jobs when it has them, not while a person waits.
- No cache, queue or new service without a need you can show. Simple and measured comes first.
