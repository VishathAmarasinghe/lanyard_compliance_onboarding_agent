"""What the knowledge test agent (SPEC-31) and the case copilot (SPEC-35) share.

- `citations`: the grounded-answer check: a sentence stays only when it cites a tag this turn
  produced and every phrase it quotes is in the cited text.
- `policy`: the policy tools (the rule checklist, the policy search and reading a passage),
  scoped by the server and never by the model.
"""
