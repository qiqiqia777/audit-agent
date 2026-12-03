"""Verify bounded price-scope answers against backend-authorized conversation events."""
import re


# Complete, supported binary questions only. Other wording stays a clarification.
QUESTIONS = {
    'software': {
        '报价是每席位价格，还是全部席位合计？': ('per_seat', 'all_seats'),
        '单账号还是全部账号？': ('per_seat', 'all_seats'),
    },
    'equipment': {'报价为每件单价还是整批总价？': ('unit', 'total')},
}
SELECTORS = {'前者': 0, '后者': 1}


def answer_value(body, options):
    return options[SELECTORS[body.strip().rstrip('。.!！')]] if body.strip().rstrip('。.!！') in SELECTORS else None


def prior_answer_value(body, options, category):
    selected = answer_value(body, options)
    if selected is not None:
        return selected
    labels = ({'每席位': 'per_seat', '单账号': 'per_seat', '全部席位': 'all_seats',
               '全部账号': 'all_seats'} if category == 'software' else
              {'每件单价': 'unit', '整批总价': 'total'})
    match = re.fullmatch(r'(?:费用口径[：:]\s*)?(' + '|'.join(labels) + r')[。.!！]?', body.strip())
    return labels[match[1]] if match and labels[match[1]] in options else None


def verify_reference(snapshot, field, value, proof):
    required = {'question_source', 'reply_source', 'question_quote', 'reply_quote'}
    if field != 'price_basis' or set(proof) != required or any(
        not isinstance(proof[k], str) or not proof[k].strip() for k in required
    ):
        raise ValueError('指代证据须提供完整问句、回复及来源编号，仅支持报价范围')
    view = snapshot.get('conversation', {})
    if view.get('application_id') != snapshot['id'] or view.get('version') != snapshot['version']:
        raise ValueError('会话不属于当前申请快照')
    events = view.get('events', [])
    by_source = {e['source']: e for e in events}
    question = by_source.get(proof['question_source'])
    reply = by_source.get(proof['reply_source'])
    if not question or not reply or (
        not question['source'].startswith('followup_attempt:')
        or question['direction'] != 'outbound' or question['state'] != 'sent'
        or reply['direction'] != 'inbound' or reply['state'] != 'received'
        or reply['reply_status'] != 'unique' or reply['reply_to'] != [question['source']]
        or question['order'] is None or reply['order'] is None or question['order'] >= reply['order']
    ):
        raise ValueError('问答必须关联实际已发送问题与唯一员工回复，完整原文不可截断')
    for field, event in [('question_quote', question), ('reply_quote', reply)]:
        if event['body'] != proof[field]:
            raise ValueError(f'{field} 与完整原文不一致，须从 read_request 逐字复制，包括首尾空白和换行，不可截断')
    inbound = [e for e in events if e['direction'] == 'inbound']
    if not inbound or inbound[-1]['source'] != reply['source']:
        raise ValueError('指代证据须来自最新员工回复，不能回用旧回答')
    matches = [options for text, options in QUESTIONS.get(snapshot['category'], {}).items()
               if text in question['body']]
    if len(matches) != 1 or question['body'].count('还是') != 1:
        raise ValueError('问句选项不唯一或不受支持，请继续澄清')
    options = matches[0]
    resolved = answer_value(reply['body'], options)
    prior = []
    if reply['body'].strip().rstrip('。.!！') == '按上次说的':
        prior = [e for e in inbound if e['reply_status'] == 'unique'
                 and e['reply_to'] == [question['source']]
                 and e['order'] is not None and question['order'] < e['order'] < reply['order']
                 and prior_answer_value(e['body'], options, snapshot['category']) is not None]
        previous = [e for e in inbound if e['order'] is not None
                    and question['order'] < e['order'] < reply['order']]
        if len(prior) == 1 and previous and previous[-1]['source'] == prior[0]['source']:
            resolved = prior_answer_value(prior[0]['body'], options, snapshot['category'])
    if resolved is None or value != resolved:
        raise ValueError('指代回答未唯一确认该值，请省略该字段并继续澄清')
    return proof | {'resolved_value': resolved, 'snapshot_version': snapshot['version'],
                    'prior_replies': [{'source': e['source'], 'quote': e['body']} for e in prior]}




def needs_reference(snapshot):
    inbound = [e for e in snapshot.get('conversation', {}).get('events', [])
               if e['direction'] == 'inbound']
    return bool(inbound and re.search('前者|后者|按上次说的', inbound[-1]['body']))

def explicit_basis(text, category):
    # Only complete supported clauses establish a scope; uncertain prose is not parsed.
    if re.search('不|未|尚|待|否|可能|或|[?？]', text):
        return set()
    patterns = ({'per_seat': r'每个席位|每席位|每席|每个账号|每账号|单账号|单席|per_seat',
                 'all_seats': r'(?:全部席位|所有席位|全部账号|所有账号)(?:合计)?|all_seats'}
                if category == 'software' else
                {'unit': r'每件|单价|unit', 'total': r'整批|总价|total'})
    clauses = [s.strip() for s in re.split(r'[，,。；;\n]', text) if s.strip()]
    result = set()
    for value, pattern in patterns.items():
        grammar = (r'(?:费用口径[：:]\s*)?(?:' + pattern +
                   r')(?:(?:每个月|每月|每年|每季度)?(?:费用)?[0-9]+(?:\.[0-9]+)?元)?')
        if any(re.fullmatch(grammar, clause) for clause in clauses):
            result.add(value)
    return result

def validate_evidence(snapshot, materials, evidence):
    if not isinstance(evidence, dict) or evidence.keys() != materials.keys():
        raise ValueError('每项材料都须提供原文依据')
    checked = {}
    for field, quote in evidence.items():
        if isinstance(quote, dict):
            checked[field] = verify_reference(snapshot, field, materials[field], quote)
        elif (not isinstance(quote, str) or not quote.strip()
              or not any(quote in s for s in snapshot['sources'])
              or re.search('前者|后者|按上次说的', quote)):
            raise ValueError(f'{field} 的原文依据无法核对；指代回答须提供关联问答证据')
        else:
            if field == 'price_basis':
                if needs_reference(snapshot):
                    raise ValueError('最新员工回复依赖问答，不能回用旧报价范围；请提交关联证据或省略')
                source = next(s for s in reversed(snapshot['sources']) if quote in s)
                expected = {materials[field]}
                if (explicit_basis(quote, snapshot['category']) != expected
                        or explicit_basis(source, snapshot['category']) != expected):
                    raise ValueError('报价范围须有明确一致的员工原文，否则须提供合法关联问答证据')
            checked[field] = quote
    return checked
