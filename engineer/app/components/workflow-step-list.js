import Icon from "./ui-icon";

const statusLabels = {
  done: "完成", running: "进行中", repairing: "修复中", failed: "失败", stopped: "中断", waiting: "待执行",
};

export default function WorkflowStepList({ steps }) {
  return <ol className="workflow-steps">
    {steps.map(({ id, label, detail, status, repair, dependencies, attempts }, index) =>
      <li key={id} className={`workflow-step ${status}`}>
        <span className="workflow-marker" aria-hidden="true">
          {status === "done" ? <Icon name="check" /> : ["failed", "stopped"].includes(status) ? <Icon name="alert" />
            : ["running", "repairing"].includes(status) ? <span className="progress-spinner" /> : index + 1}
        </span>
        <span>{label}{detail && <small>{detail}</small>}
          {repair && <small>{repair}</small>}
          {dependencies?.length > 0 && <small>依赖 {dependencies.join("、")}</small>}
        </span>
        <span>{statusLabels[status] || status}{attempts > 1 && <small>{attempts} 次执行</small>}</span>
      </li>
    )}
  </ol>;
}
