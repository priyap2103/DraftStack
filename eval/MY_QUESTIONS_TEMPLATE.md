# Write 10 questions yourself

Rules (this is what makes the test honest):
1. Write them BEFORE reading the documents, as if you were a client or a colleague of BrightPixel Digital.
2. Do not copy words from the files. Ask the way a person talks.
3. Mix types: a price, an exclusion, a timeline, a policy, "what did we promise client X", a question the
   documents cannot answer (mark those OUT OF SCOPE).
4. Do not look at the results file or at my questions while writing.

Send me the list in this shape (one per line):

    1. <your question>   | type: price | scope | exclusion | timeline | policy | similar_work | out_of_scope
    2. ...

I then find the exact passage that answers each one and add them to a separate file, `eval/heldout_questions.json`,
so we never tune the system on questions it has already seen.

Same again for the real-world documents once you have downloaded them: 5 questions per document you could
plausibly ask about it, written before reading it.
