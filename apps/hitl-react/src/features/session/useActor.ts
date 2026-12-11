import { useAppSelector } from "@/app/hooks";
import { selectSession, type Session } from "@/shared/session";

/** The signed-in actor. Only valid below <RequireSession>, which guarantees a session. */
export function useActor(): Session {
  const session = useAppSelector(selectSession);
  if (!session) throw new Error("useActor() must be rendered below <RequireSession>");
  return session;
}
