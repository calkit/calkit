// @vitest-environment jsdom
import { beforeEach, describe, expect, it } from "vitest"
import {
  getAccessLinkTokenForUrl,
  getTodoSecretHeaders,
  saveAccessLinkToken,
  saveTodoSecret,
} from "./guestAccess"

describe("guestAccess", () => {
  beforeEach(() => localStorage.clear())
  it("finds a project's link token from an API request's URL", () => {
    saveAccessLinkToken("Pat", "Paper", "tok")
    // As the client gives it, with the API's address and its path
    expect(
      getAccessLinkTokenForUrl(
        "http://localhost:5173/_api/projects/pat/paper/part-access/current?path=a",
      ),
    ).toBe("tok")
    expect(
      getAccessLinkTokenForUrl("https://api.calkit.io/projects/pat/paper"),
    ).toBe("tok")
    expect(getAccessLinkTokenForUrl("/projects/pat/paper/todos")).toBe("tok")
    // Another project's, or what's about no project, gets none
    expect(getAccessLinkTokenForUrl("/projects/pat/other/todos")).toBeNull()
    expect(getAccessLinkTokenForUrl("/user/todos")).toBeNull()
    expect(getAccessLinkTokenForUrl(undefined)).toBeNull()
  })
  it("keeps a to-do secret by project", () => {
    expect(getTodoSecretHeaders("pat", "paper")).toEqual({})
    saveTodoSecret("pat", "paper", "s3")
    expect(getTodoSecretHeaders("Pat", "Paper")).toEqual({
      "X-Todo-Secret": "s3",
    })
    saveTodoSecret("pat", "paper", null)
    expect(getTodoSecretHeaders("pat", "paper")).toEqual({})
  })
})
