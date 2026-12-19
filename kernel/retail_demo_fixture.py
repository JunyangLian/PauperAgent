"""Deterministic offline fixture used by the portable Windows demo.

No API requests and no model intelligence: the fixture returns the same
structured artifacts the real teacher and worker are asked to produce.
"""
import json

from .retail_admission import NEGATIVE_RULES
from .retail_samples import DEMO_ITEMS, DEMO_REVIEW, NEW_ITEMS, TEACHER_RULES


class RetailDemoClient:
    retail_demo = True
    model = 'offline-scripted-fixture / no LLM'
    supports_prompt_cache = False
    last_completion_metadata = {}

    def __init__(self):
        self.prompts = []

    def complete(self, prompt, max_new_tokens, **kwargs):
        self.prompts.append(prompt)
        self.last_completion_metadata = {
            'input_tokens': None, 'output_tokens': None,
            'source': 'scripted_fixture_no_model', 'api_requests': 0}
        if 'Give one short targeted guidance' in prompt:
            return ('- Match the requested product to the exact order line SKU.\n'
                    '- When a SKU maps to multiple lines and the message omits order_line_no, '
                    'keep it as a hold with ambiguous_order_line.\n'
                    '- Use the stated quantity and the source order line when line_no is present.')
        if 'Complete one verified after-sales demonstration' in prompt:
            return json.dumps(DEMO_REVIEW, ensure_ascii=False)
        if 'Extract the reusable extraction rules' in prompt:
            rules = NEGATIVE_RULES if 'deprecated' in prompt else TEACHER_RULES
            return json.dumps({'rules': rules, 'escalations': []},
                              ensure_ascii=False)
        if 'Extract every after-sales request' in prompt:
            items = DEMO_ITEMS if '554495' in prompt else NEW_ITEMS
            return json.dumps({'items': items}, ensure_ascii=False)
        return 'invalid extraction'

    def chat(self, prompt, max_new_tokens=1024, **kwargs):
        """Chat-completions style entry used by the adaptive routing path."""
        text = self.complete(prompt, max_new_tokens)
        return text, dict(self.last_completion_metadata)

    def chat_messages(self, messages, max_new_tokens, *, tools=None, tool_choice='auto'):
        """Multi-turn entry used by adaptive/native retry paths; stays fully offline."""
        prompt = '\n'.join(str(item.get('content') or '') for item in (messages or []))
        text = self.complete(prompt, max_new_tokens)
        meta = dict(self.last_completion_metadata)
        return {'role': 'assistant', 'content': text}, meta
