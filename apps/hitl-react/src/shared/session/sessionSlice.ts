import { createSlice, type PayloadAction } from "@reduxjs/toolkit";
import type { Session } from "./session";

export interface SessionState {
  current: Session | null;
  /** Why the last session ended without the user asking (e.g. it expired and the BFF answered 401). */
  notice: string | null;
}

const initialState: SessionState = { current: null, notice: null };

export const sessionSlice = createSlice({
  name: "session",
  initialState,
  reducers: {
    signedIn: (_state, action: PayloadAction<Session>) => ({
      current: action.payload,
      notice: null,
    }),
    signedOut: () => initialState,
    sessionRejected: (_state, action: PayloadAction<string>) => ({
      current: null,
      notice: action.payload,
    }),
  },
  selectors: {
    selectSession: (state) => state.current,
    selectSessionNotice: (state) => state.notice,
  },
});

export const { signedIn, signedOut, sessionRejected } = sessionSlice.actions;
export const { selectSession, selectSessionNotice } = sessionSlice.selectors;
/** The slice of RootState that session selectors read; lets shared/ code stay store-agnostic. */
export type SessionRootState = Parameters<typeof selectSession>[0];
