import type { ActorRole } from "@/shared/session";

/** Backend: erp_integration/router.py ViewerActorDep / AdminActorDep. */
export const ERP_VIEWER_ROLES: readonly ActorRole[] = ["CHECKER", "ADMIN"];
export const ERP_OPERATOR_ROLES: readonly ActorRole[] = ["ADMIN"];
