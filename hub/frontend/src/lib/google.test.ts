import { beforeEach, describe, expect, it } from "vitest"

import {
  consumeGoogleFileToSelect,
  consumeGoogleOAuthState,
  createGoogleOAuthState,
} from "./google"

class SessionStorageMock {
  private store = new Map<string, string>()

  getItem(key: string): string | null {
    return this.store.get(key) ?? null
  }

  setItem(key: string, value: string): void {
    this.store.set(key, value)
  }

  removeItem(key: string): void {
    this.store.delete(key)
  }
}

describe("Google OAuth state", () => {
  beforeEach(() => {
    Object.defineProperty(globalThis, "sessionStorage", {
      value: new SessionStorageMock(),
      writable: true,
      configurable: true,
    })
  })

  it("keeps the file to select until Google is connected, once", () => {
    const state = createGoogleOAuthState("file-1")
    expect(consumeGoogleOAuthState()).toBe(state)
    expect(consumeGoogleFileToSelect()).toBe("file-1")
    expect(consumeGoogleFileToSelect()).toBeUndefined()
  })

  it("forgets the file from a flow that was abandoned", () => {
    createGoogleOAuthState("file-1")
    createGoogleOAuthState()
    expect(consumeGoogleFileToSelect()).toBeUndefined()
  })
})
