"""Pick the memories worth showing the model: word matches, their linked neighbours and the core ones.

The imported ``embeddingInt8`` vectors are not used: the model that made them is unknown, so a new
query cannot be embedded into the same space.
"""

import math
import re
from collections import Counter
from typing import Any, Dict, List

_WORD = re.compile(r'[^\W_]{3,}', re.UNICODE)
_STOP = frozenset(
    'the and for that this with you your are was were have has had not but from they them his her she him its our '
    'out about what when where how who why can could would should will just like into than then there their been '
    'user users'.split()
)


def words(text: str) -> List[str]:
    return [w for w in (m.lower() for m in _WORD.findall(text)) if w not in _STOP]


def recall(
    query: str, memories: List[Dict[str, Any]], connections: List[Dict[str, str]], limit: int = 20
) -> Dict[str, List]:
    """``{'memories': [...], 'links': [(from_id, type, to_id)]}``, oldest memory first."""
    by_id = {m['id']: m for m in memories}
    docs = {m['id']: Counter(words(m['description'])) for m in memories}
    wanted = set(words(query))
    frequency = Counter(w for doc in docs.values() for w in wanted if w in doc)
    average = sum(sum(d.values()) for d in docs.values()) / len(docs) if docs else 1

    def score(doc: Counter) -> float:
        length = sum(doc.values())
        total = 0.0
        for word in wanted:
            if doc[word]:
                rarity = math.log(1 + (len(docs) - frequency[word] + 0.5) / (frequency[word] + 0.5))
                total += rarity * doc[word] * 2.2 / (doc[word] + 1.2 * (0.25 + 0.75 * length / (average or 1)))
        return total

    scored = sorted(((score(doc), memory_id) for memory_id, doc in docs.items()), reverse=True)
    matches = [memory_id for value, memory_id in scored if value > 0][: limit // 2]

    neighbours = []
    for edge in connections:
        for near, far in ((edge['fromId'], edge['toId']), (edge['toId'], edge['fromId'])):
            if near in matches and far in by_id:
                neighbours.append(far)

    newest = sorted(memories, key=lambda m: m.get('dateCreated', ''), reverse=True)
    core = sorted(memories, key=lambda m: int(m.get('useCount', 0)), reverse=True)

    chosen: Dict[str, None] = {}
    for group, size in ((matches, limit // 2), (neighbours, limit // 4), ([m['id'] for m in core], 4)):
        for memory_id in [i for i in group if i not in chosen][:size]:
            chosen[memory_id] = None
    for memory in newest:
        if len(chosen) >= limit:
            break
        chosen[memory['id']] = None

    selected = sorted((by_id[i] for i in chosen), key=lambda m: m.get('dateCreated', ''))
    links = [
        (c['fromId'], c['connectionType'], c['toId'])
        for c in connections
        if c['fromId'] in chosen and c['toId'] in chosen
    ]
    return {'memories': selected, 'links': links}
