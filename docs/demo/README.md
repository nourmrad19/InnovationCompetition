# Agents demo, screenshot by screenshot

Taken from the real dashboard on the simulated burst of the demo (`replay --cls burst`, seed 10: about 17-35 m³/h at
node n215). Assistant in offline mode (no LLM key). Follow-up delays were run with an accelerated clock, so the later
times in the timelines are ahead of the wall clock.

| Image | Agent | What it shows |
|---|---|---|
| [01](01-veilleur-fuite-detectee.png) | Veilleur (watch) | The burst is detected: siren banner, leak zone on the map, critical alert |
| [02](02-verificateur-controles.png) | Vérificateur (verify) | The 4 checks with their results and the decision "Escalader" with the reason |
| [03](03-repartiteur-plan-propose.png) | Répartiteur (dispatch) | Incident card: plan, work order text, team SMS; nothing is sent before Approuver / Modifier / Rejeter |
| [04](04-repartiteur-approuve.png) | Répartiteur | After approval: work order n°1 created, SMS sent to the team, written in the timeline |
| [05](05-suivi-relance-escalade.png) | Suivi (follow-up) | Work order still not taken: reminder ("RAPPEL") after 15 min, escalation ("ESCALADE") after 45 min |
| [06](06-suivi-pression-alerte-rouverte.png) | Suivi | After "done", the pressure near the leak did not recover (−1.23 m): alert reopened, the card asks again |
| [07](07-verificateur-capteur-en-panne.png) | Vérificateur | Same place with a broken sensor next to it: decision "Abaisser", check the sensors first |
| [08](08-salle-de-controle-agents.png) | All four | Huawei Cloud tab: from leak to SMS, the control room of the 4 agents and their activity feed |
| [09](09-assistant-chat.png) | Assistant | Chat: why the alert was raised and which valves to close, with the tools it used |
