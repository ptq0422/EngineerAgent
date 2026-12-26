"use client";

import { usePathname } from "next/navigation";
import { useEffect, useState } from "react";
import Workspace from "./workspace";

export default function WorkbenchHost(props) {
  const visible = usePathname() === "/";
  const [visited, setVisited] = useState(visible);
  useEffect(() => {
    if (visible) setVisited(true);
  }, [visible]);

  // Direct links to resources or live modeling should not start a background conversation.
  if (!visited && !visible) return null;
  return <div hidden={!visible} inert={!visible} style={{ display: visible ? "contents" : "none" }}>
    <Workspace {...props} visible={visible} />
  </div>;
}
