"use client";

import Icon from "./ui-icon";
import EmptyState from "./ui/empty-state";

function insertionLabel(entity) {
  const point = entity.insertionPoint;
  const [x, y] = Array.isArray(point) ? point : [point?.x, point?.y];
  const format = value => Number(value.toFixed(3)).toString();
  return [x, y].every(Number.isFinite) ? `${format(x)}, ${format(y)}` : "";
}

export default function DrawingComponentList({ groups, current, locate }) {
  if (!groups.length) return <EmptyState icon="component" title="本图没有组件图块" />;

  const total = groups.reduce((count, group) => count + group.instances.length, 0);
  return <div className="drawing-component-inventory">
    <p className="entity-result-count">{groups.length} 种图块 · {total} 处实例</p>
    <ul className="drawing-component-groups">
      {groups.map(group => <li key={group.key}>
        <details open={groups.length === 1 ? true : undefined}>
          <summary>
            <span className="drawing-component-symbol"><Icon name="component" /></span>
            <span className="drawing-component-heading"><strong title={group.label}>{group.label}</strong><small>{group.origin}</small></span>
            <span className="drawing-component-count">{group.instances.length}</span>
            <Icon name="chevron" />
          </summary>
          <ul className="drawing-component-instances" aria-label={`${group.label}的位置`}>
            {group.instances.map((entity, index) => <li key={entity.handle || index}>
              <button type="button" aria-pressed={current === entity} onClick={() => locate(entity)}
                title={entity.layer ? `图层 ${entity.layer}` : undefined}>
                <span>{entity.handle ? `#${entity.handle}` : `实例 ${index + 1}`}</span>
                <small>{insertionLabel(entity)}</small><Icon name="expand" />
              </button>
            </li>)}
          </ul>
        </details>
      </li>)}
    </ul>
  </div>;
}
