---
name: relate
description: "typed relationship map: how/why one note relates to its vault neighbors"
argument-hint: "<note> [--n=8]"
metadata:
  internal: true
---
Relate from the vault: $ARGUMENTS

Map how and why this note relates to its most relevant neighbors in the vault. Resolve the note, then pull its top 8 related notes via silica's relatedness (the fusion of embeddings + co-occurrence), or as many as the arguments ask for with --n=. Read the target and each neighbor enough to judge the link, and note which neighbors the target already [[wikilinks]].
Output in chat a Markdown table: | Neighbor | Relation | Why | Link |. For Relation pick the type that fits; common ones: prerequisite (the neighbor must be understood before the target), unlocks (the target must be understood before the neighbor), elaborates, contradicts, sibling, example-of, alternative-to. Why is one line grounded in the notes. Link is 'required' if the target's `requires:` frontmatter already names the neighbor, [[the neighbor]] if already linked, else 'latent'. Cite every neighbor as a [[wikilink]]. If a neighbor is `contested: true` or contradicts the target, say so in the Why column, and offer to record the contradiction with silica_flag_note; only run it once the reader says so.
After the table, when silica_require is available (load it if it is offered as loadable), offer to record each prerequisite and unlocks row not already 'required', one numbered line per pair: "the target requires the neighbor" for prerequisite, "the neighbor requires the target" for unlocks. Record only the pairs the reader accepts, one silica_require call each (name = the note that requires, prerequisite = the one read first).
READ-ONLY apart from that flag and those accepted pairs: do not create, edit, patch, or move any note.
