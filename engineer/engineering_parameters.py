"""Resolve explicit parameter references before a plan is confirmed."""
import copy
import math
import re

from starlette.exceptions import HTTPException

FACTORS = {'mm': 1, '毫米': 1, 'cm': 10, '厘米': 10, 'm': 1000, '米': 1000,
           'in': 25.4, '英寸': 25.4, 'ft': 304.8, '英尺': 304.8}


def bind_geometry(payload, bindings, snapshot, unit):
    result = copy.deepcopy(payload)
    parameters = {row['name']: row for row in snapshot['rows']}
    for path, name in (bindings or {}).items():
        if not re.fullmatch(r'(?:entities|edits|additions)\.\d+\.(?:radius|points\.\d+\.[01]|delta\.[012])', path):
            raise HTTPException(422, f'不支持的参数绑定位置：{path}')
        row = parameters.get(name)
        if row is None:
            raise HTTPException(422, f'共享参数不存在：{name}')
        try:
            value = float(row['value'])
            source_unit = row['unit'].strip()
            if source_unit:
                if source_unit not in FACTORS or unit not in FACTORS:
                    raise ValueError('unit')
                value *= FACTORS[source_unit] / FACTORS[unit]
            if not math.isfinite(value):
                raise ValueError('number')
            target = result
            parts = path.split('.')
            for part in parts[:-1]:
                target = target[int(part)] if isinstance(target, list) else target[part]
            key = int(parts[-1]) if isinstance(target, list) else parts[-1]
            target[key] = value
        except (ValueError, KeyError, IndexError, TypeError):
            raise HTTPException(422, f'共享参数 {name} 无法用于该尺寸，请检查数值、单位和绑定位置。') from None
    return result


def bind_text(value, snapshot):
    parameters = {row['name']: row for row in snapshot['rows']}
    def replace(match):
        name = match.group(2)
        row = parameters.get(name)
        if row is None:
            if match.group(1):
                raise HTTPException(422, f'共享参数不存在：{name}')
            return match.group(0)
        suffix = value[match.end():].lstrip()
        # A model may already include the confirmed unit immediately after a token.
        explicit_unit = bool(row['unit']) and re.match(re.escape(row['unit']) + r'(?![A-Za-z])', suffix)
        return row['value'] + ((' ' + row['unit']) if row['unit'] and not explicit_unit else '')
    return re.sub(r'\{\{(参数:)?([^{}]+)\}\}', replace, value)
