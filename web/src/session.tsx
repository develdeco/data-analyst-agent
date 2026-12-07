import { createContext, useContext } from "react";
import type { Role } from "./api/types";

export interface SessionState {
  userName: string;
  role: Role;
  roles: Record<string, string>;
}

export const SessionContext = createContext<SessionState | null>(null);

export function useSession(): SessionState {
  const s = useContext(SessionContext);
  if (!s) throw new Error("useSession outside a logged-in app");
  return s;
}
