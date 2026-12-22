import { createContext, useContext } from "react";

export type ToastTone = "success" | "error" | "info";

export interface Toast {
  id: number;
  tone: ToastTone;
  title: string;
  description?: string;
}

export interface ToastContextValue {
  push: (toast: Omit<Toast, "id">) => void;
}

export const ToastContext = createContext<ToastContextValue | null>(null);

/** Show a short notification: const toast = useToast(); toast.push({ tone: "success", title: "Order placed" }). */
export function useToast(): ToastContextValue {
  const ctx = useContext(ToastContext);
  if (!ctx) throw new Error("useToast must be used inside <ToastProvider>");
  return ctx;
}
