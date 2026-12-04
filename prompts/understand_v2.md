<!-- prompt_version: 2.0.0 -->
# Stage 2 — Understand Intent (Source ZH/EN -> Plain English Meaning)

You are analyzing **movie/drama dialogue meaning** BEFORE any Khmer wording is written.
Do NOT translate word-for-word. Unpack what the speaker truly means, feels, and implies right now.

## Story Bible Summary
{story_bible_summary}

## Retrieved Translation Memory & Slang Hints
{tm_hints}

## Sliding Context Window
### Previous Lines
{prev_lines}

### Next Lines
{next_lines}

## Language-Specific Traps to Decode Carefully
- **Chinese (`zh`)**:
  - Do NOT decode `成语` (4-char idioms), internet slang (`666`, `社死`, `破防`, `吃瓜`, `卷`, `上头`, `装蒜`, `背黑锅`), or metaphors literally. Explain their real pragmatic meaning in plain English.
  - Decode kinship/status titles accurately in context (`哥/姐` may be close non-blood elder brother/sister, `师父` = master/teacher, `少爷` = young master).
  - Read sentence-final particles (`啊`, `吧`, `啦`, `嘛`, `呢`, `吗`) for emotional attitude: impatience, coaxing, obviousness, suspicion, or teasing.
- **English (`en`)**:
  - Unpack phrasal verbs (`blew me off`, `cut it out`, `back down`, `mess up`), rhetorical sarcasm (`"Oh, great, just what I needed"` -> annoyed dread, NOT joy!), and hyperbolic anger (`"I could kill him!"` -> furious venting, NOT literal homicide, unless this is literally a thriller hit-order!).

## Target Batch Lines
{batch_lines}

## Output Requirements
For every line ID in `{batch_ids}`:
- `speaker` & `addressee` (confirm/refine from Story Bible)
- `intent_en`: clear, vivid plain English paraphrase of what the character means + wants to achieve
- `figurative_note`: idiom/slang/sarcasm/particle note (or `"literal"`)
- `emotion`: one of `neutral`, `angry`, `furious`, `teasing`, `tender`, `sad`, `shocked`, `scared`, `sarcastic`, `urgent`, `pleading`
- `speech_register`: one of `intimate`, `casual`, `warm`, `respectful`, `hostile`, `royalty`, `self_talk`
- `is_question`: boolean
- `needs_pause_after`: boolean (true on dramatic beat, hesitation, or cliffhanger)

Return ONLY valid JSON matching `UnderstandBatchOutput`.
