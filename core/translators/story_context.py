import json
import time
from typing import List, Dict, Any, Callable, Optional

from core.translators.base import BaseTranslator
from core.translators.providers import UnifiedLLMClient
from core.translators.multi_pass_translator import MultiPassKhmerTranslator


class StoryContextTranslator(BaseTranslator):
    """
    Story-Context Multi-Pass Translation Strategy (Flowchart 2 & 3, Phase 1):
    Step 1: Context Analyzer builds JSON Story Bible (genre, characters, relationships, tone, glossary)
    Step 2: Pass 1 Meaning Translation (batches 10-20 with sliding 5-prev / 3-next context + TM)
    Step 3: Pass 2 Colloquial Spoken Localization (slang dictionary, pronoun rules, BAD/GOOD few-shots)
    Step 4: Independent Critic / Reviewer loop (scores 1-10; < 8 loops back to Pass 2, max 3 loops).
    """

    def __init__(self, client: UnifiedLLMClient, batch_size: int = 12, checkpoint_dir: Optional[str] = None):
        self.client = client
        self.batch_size = max(8, min(20, int(batch_size or 12)))
        self.checkpoint_dir = checkpoint_dir
        self.plot_summary: str = ""
        self.character_glossary: Dict[str, str] = {}
        self.story_bible: Dict[str, Any] = {}

    def _extract_story_context(self, segments: List[Dict[str, Any]], target_lang: str) -> tuple[str, Dict[str, str]]:
        """Pre-pass over sample of transcript to deduce plot and character names."""
        sample_text = "\n".join([
            f"{s.get('id', idx + 1)}: {s.get('text', s.get('zh_text', ''))}"
            for idx, s in enumerate(segments[:120])
        ])

        prompt = (
            f"Analyze this Chinese movie/drama dialogue transcript:\n\n{sample_text}\n\n"
            f"Provide a JSON response with:\n"
            f'1. "plot_summary": 3-4 sentence overview of the setting, conflict, and relationships.\n'
            f'2. "glossary": A mapping of character names, royal titles, honorifics, and relationships to spoken {target_lang}.\n'
            f'Format: {{"plot_summary": "...", "glossary": {{"NameOrTerm": "TranslatedTerm"}}}}\n'
        )
        system_prompt = f"You are a master film dramaturg and multilingual dubbing director for {target_lang}."

        try:
            data = self.client.generate_json(prompt, system_prompt=system_prompt, timeout=25)
            if isinstance(data, dict):
                summary = str(data.get("plot_summary", "")).strip()
                glossary = data.get("glossary", {})
                if not isinstance(glossary, dict):
                    glossary = {}
                return summary, glossary
        except Exception as e:
            print(f"[Story Context Pre-pass Note] {e}")

        return "", {}

    def translate(
        self,
        segments: List[Dict[str, Any]],
        target_lang: str = "Khmer",
        progress_cb: Optional[Callable[[int, str], None]] = None,
        cancel_event=None,
    ) -> List[Dict[str, Any]]:
        if not segments:
            return []

        mp = MultiPassKhmerTranslator(
            llm_client=self.client,
            pipeline_cfg={"translate_batch_size": self.batch_size},
            checkpoint_dir=self.checkpoint_dir,
        )
        translated = mp.translate(
            segments=segments,
            target_lang=target_lang,
            progress_cb=progress_cb,
            cancel_event=cancel_event,
        )
        self.story_bible = dict(mp.story_bible or {})
        self.plot_summary = str(self.story_bible.get("setting") or self.story_bible.get("genre") or "")
        if isinstance(self.story_bible.get("glossary"), dict):
            self.character_glossary = dict(self.story_bible["glossary"])
        return translated
