import { RightOutlined } from "@ant-design/icons";
import type { ReactNode } from "react";

export function Disclosure({
  label,
  children,
  className = "",
}: {
  label: ReactNode;
  children: ReactNode;
  className?: string;
}) {
  return (
    <details className={`disclosure ${className}`.trimEnd()}>
      <summary>
        <RightOutlined className="disclosure-icon" aria-hidden="true" />
        <span>{label}</span>
      </summary>
      {children}
    </details>
  );
}
