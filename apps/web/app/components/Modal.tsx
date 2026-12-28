"use client";

import { useEffect, useRef, type ReactNode } from "react";
import s from "./Discovery.module.css";

export function Modal({ title, children, close }: { title: string; children: ReactNode; close: () => void }) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const el = ref.current!;
    el.showModal();
    return () => el.close();
  }, []);
  return (
    <dialog
      className={s.dialog}
      ref={ref}
      aria-label={title}
      onClick={(e) => {
        if (e.target === ref.current) close(); // the backdrop
      }}
      onCancel={(e) => {
        e.preventDefault();
        close();
      }}
    >
      <div className={s.row}>
        <h2>{title}</h2>
        <button type="button" onClick={close} aria-label="Close">
          ×
        </button>
      </div>
      {children}
    </dialog>
  );
}
