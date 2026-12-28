"use client";

import { Children, Fragment, isValidElement, type ReactNode } from "react";
import { Select, type SelectOption } from "./Select";

type Props = {
  value: string | number;
  onChange: (e: { target: { value: string } }) => void;
  children: ReactNode;
  "aria-label": string;
  disabled?: boolean;
  className?: string;
  bare?: boolean;
};

const words = (node: ReactNode): string => Children.toArray(node).map((n) => (typeof n === "string" || typeof n === "number" ? String(n) : "")).join("");

function read(children: ReactNode): SelectOption[] {
  return Children.toArray(children).flatMap((c): SelectOption[] => {
    if (!isValidElement<{ value?: string | number; children?: ReactNode }>(c)) return [];
    if (c.type === Fragment) return read(c.props.children);
    return [{ value: String(c.props.value ?? ""), label: words(c.props.children) }];
  });
}

/** The app's dropdown (Select), written like a native one with <option> children. */
export function SelectBox({ value, onChange, children, disabled, className, bare, "aria-label": label }: Props) {
  return (
    <Select value={String(value)} options={read(children)} onChange={(v) => onChange({ target: { value: v } })} label={label}
      disabled={disabled} className={className} variant={bare ? "bare" : "field"} />
  );
}
