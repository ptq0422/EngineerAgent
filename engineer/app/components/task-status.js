import { taskState } from "../lib/task-progress.mjs";
import Badge from "./ui/badge";
import Icon from "./ui-icon";

export default function TaskStatus({ task, ...props }) {
  const { label, tone, icon } = taskState(task);
  const marker = icon === "spinner" ? <span className="progress-spinner" aria-hidden="true" /> : icon && <Icon name={icon} />;
  return <Badge className="task-status" tone={tone} icon={marker} {...props}>{label}</Badge>;
}
