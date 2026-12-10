import { describe, expect, it } from "vitest";
import { askAgent, onAskAgent } from "../askAgent";

describe("askAgent", () => {
  it("delivers the question to a listener on the same target", () => {
    const target = new EventTarget();
    const heard: string[] = [];
    onAskAgent((message) => heard.push(message), target);
    askAgent("I want a $30 refund on invoice in_m1", target);
    expect(heard).toEqual(["I want a $30 refund on invoice in_m1"]);
  });

  it("stops listening after cleanup", () => {
    const target = new EventTarget();
    const heard: string[] = [];
    const stop = onAskAgent((message) => heard.push(message), target);
    stop();
    askAgent("hello", target);
    expect(heard).toEqual([]);
  });

  it("ignores empty questions", () => {
    const target = new EventTarget();
    const heard: string[] = [];
    onAskAgent((message) => heard.push(message), target);
    askAgent("   ", target);
    expect(heard).toEqual([]);
  });
});
