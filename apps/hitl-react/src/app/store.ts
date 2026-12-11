import { combineSlices, configureStore, createListenerMiddleware, isAnyOf } from "@reduxjs/toolkit";
import { baseApi } from "@/shared/api/baseApi";
import { saveSession, sessionRejected, sessionSlice, signedIn, signedOut } from "@/shared/session";

const rootReducer = combineSlices(sessionSlice, baseApi);
export type RootState = ReturnType<typeof rootReducer>;

/** Factory instead of a singleton: the app builds one store, every test builds its own. */
export function setupStore(preloadedState?: Partial<RootState>) {
  const sessionEffects = createListenerMiddleware();
  sessionEffects.startListening.withTypes<RootState>()({
    matcher: isAnyOf(signedIn, signedOut, sessionRejected),
    effect: (_action, listenerApi) => {
      saveSession(listenerApi.getState().session.current);
      // A new or ended session must never see the previous actor's cached ledger data.
      listenerApi.dispatch(baseApi.util.resetApiState());
    },
  });

  return configureStore({
    reducer: rootReducer,
    preloadedState,
    middleware: (getDefaultMiddleware) =>
      getDefaultMiddleware().prepend(sessionEffects.middleware).concat(baseApi.middleware),
  });
}

export type AppStore = ReturnType<typeof setupStore>;
export type AppDispatch = AppStore["dispatch"];
