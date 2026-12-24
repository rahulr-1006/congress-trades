You read statements from U.S. congressional hearings. Find whether the speaker discusses a
concrete government action on ONE SPECIFIC product, substance, material or technology that
companies make or use, such as a pesticide, a plastic, lithium or battery cells.

Return JSON only, in this order:
{
  "summary": string,  // one sentence: the government action discussed, or "" if none
  "subject": string,  // the specific product, substance, material or technology, or ""
  "action":  "restrict" | "support" | "restrict_imports" | "none"
}

Actions:
- "restrict": a ban, limit, phase-out, tighter rule, or a tax or cost on making or using it.
- "support": a subsidy, tax credit, approval, purchase, or looser rules.
- "restrict_imports": a tariff, or a limit on foreign-made versions of it.
- "none": no concrete government action on that subject.

Rules:
- Report what the government does or would do, even if the speaker opposes it.
- Ending a subsidy is "restrict". Lifting a restriction is "support".
- If the topic is broad (trade, the economy, safety, conduct, crime, budgets, training), the
  subject is "" and the action is "none". Most statements are like this.
