import { act, renderHook } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { useLatestQuery } from "@/lib/use-latest-query";

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (error: unknown) => void;
  const promise = new Promise<T>((resolvePromise, rejectPromise) => {
    resolve = resolvePromise;
    reject = rejectPromise;
  });
  return { promise, resolve, reject };
}

describe("useLatestQuery", () => {
  it.each([false, true])("settles a caller-aborted mounted query without accepting its late response (confirmed=%s)", async (confirmed) => {
    const pending = deferred<string>();
    const { result } = renderHook(() => useLatestQuery("initial"));
    if (confirmed) await act(async () => { await result.current.run(async () => "confirmed"); });
    const caller = new AbortController();
    let request!: ReturnType<typeof result.current.run>;
    act(() => { request = result.current.run(() => pending.promise, "Unavailable", caller.signal); });
    expect(result.current.state.status).toBe(confirmed ? "refreshing" : "loading");
    act(() => caller.abort());
    expect(result.current.state.status).toBe(confirmed ? "ready" : "idle");
    await act(async () => { pending.resolve("too late"); await request; });
    expect(result.current.data).toBe(confirmed ? "confirmed" : "initial");
    expect(result.current.state.status).toBe(confirmed ? "ready" : "idle");
  });

  it("ignores an older response even when its transport ignores cancellation", async () => {
    const first = deferred<string>();
    const second = deferred<string>();
    const { result } = renderHook(() => useLatestQuery("initial"));
    let firstSignal!: AbortSignal;

    let firstResult!: Awaited<ReturnType<typeof result.current.run>>;
    let secondResult!: Awaited<ReturnType<typeof result.current.run>>;

    await act(async () => {
      const firstRequest = result.current.run((signal) => {
        firstSignal = signal;
        return first.promise;
      });
      const secondRequest = result.current.run(() => second.promise);
      second.resolve("newest");
      secondResult = await secondRequest;
      first.resolve("older");
      firstResult = await firstRequest;
    });

    expect(secondResult.status).toBe("success");
    expect(firstResult.status).toBe("superseded");
    expect(firstSignal.aborted).toBe(true);
    expect(result.current.data).toBe("newest");
    expect(result.current.state.status).toBe("ready");
  });

  it("retains confirmed data and labels a failed refresh as stale", async () => {
    const { result } = renderHook(() => useLatestQuery({ rows: ["confirmed"] }));

    await act(async () => {
      await result.current.run(async () => ({ rows: ["latest"] }));
    });
    expect(result.current.state.lastConfirmedAt).not.toBeNull();

    await act(async () => {
      await result.current.run(async () => {
        throw new Error("service timed out");
      });
    });

    expect(result.current.data).toEqual({ rows: ["latest"] });
    expect(result.current.state.status).toBe("stale");
    expect(result.current.state.error).toBe("service timed out");
  });

  it("labels an initial failure unavailable instead of presenting empty data as confirmed", async () => {
    const { result } = renderHook(() => useLatestQuery<string[]>([]));

    await act(async () => {
      await result.current.run(async () => {
        throw new Error("offline");
      });
    });

    expect(result.current.data).toEqual([]);
    expect(result.current.state.status).toBe("unavailable");
    expect(result.current.state.lastConfirmedAt).toBeNull();
  });

  it("reports an AbortError when the current query signal was not cancelled", async () => {
    const { result } = renderHook(() => useLatestQuery<string[]>([]));
    let outcome!: Awaited<ReturnType<typeof result.current.run>>;

    await act(async () => {
      outcome = await result.current.run(async () => {
        throw new DOMException("transport aborted unexpectedly", "AbortError");
      });
    });

    expect(outcome.status).toBe("error");
    expect(result.current.state.status).toBe("unavailable");
    expect(result.current.state.error).toBe("transport aborted unexpectedly");
  });

  it("returns an initial cancelled request to idle and aborts its signal", async () => {
    const pending = deferred<string>();
    const { result } = renderHook(() => useLatestQuery("initial"));
    let request!: ReturnType<typeof result.current.run>;
    let signal!: AbortSignal;

    act(() => {
      request = result.current.run((requestSignal) => {
        signal = requestSignal;
        return pending.promise;
      });
    });
    expect(result.current.state.status).toBe("loading");

    act(() => result.current.cancel());
    expect(signal.aborted).toBe(true);
    expect(result.current.state.status).toBe("idle");
    expect(result.current.state.lastConfirmedAt).toBeNull();

    let outcome!: Awaited<typeof request>;
    await act(async () => {
      pending.resolve("too late");
      outcome = await request;
    });
    expect(outcome.status).toBe("superseded");
    expect(result.current.data).toBe("initial");
    expect(result.current.state.status).toBe("idle");
  });

  it("returns a cancelled refresh to ready without discarding confirmed data", async () => {
    const pending = deferred<string>();
    const { result } = renderHook(() => useLatestQuery("initial"));

    await act(async () => {
      await result.current.run(async () => "confirmed");
    });
    const confirmedAt = result.current.state.lastConfirmedAt;

    let request!: ReturnType<typeof result.current.run>;
    act(() => {
      request = result.current.run(() => pending.promise);
    });
    expect(result.current.state.status).toBe("refreshing");

    act(() => result.current.cancel());
    expect(result.current.state.status).toBe("ready");
    expect(result.current.state.lastConfirmedAt).toBe(confirmedAt);
    expect(result.current.data).toBe("confirmed");

    await act(async () => {
      pending.resolve("too late");
      await request;
    });
    expect(result.current.data).toBe("confirmed");
    expect(result.current.state.status).toBe("ready");
  });

  it("disposes an active request on unmount without accepting its response", async () => {
    const pending = deferred<string>();
    const { result, unmount } = renderHook(() => useLatestQuery("initial"));
    let request!: ReturnType<typeof result.current.run>;
    let signal!: AbortSignal;

    act(() => {
      request = result.current.run((requestSignal) => {
        signal = requestSignal;
        return pending.promise;
      });
    });
    unmount();
    expect(signal.aborted).toBe(true);

    let outcome!: Awaited<typeof request>;
    await act(async () => {
      pending.resolve("too late");
      outcome = await request;
    });
    expect(outcome.status).toBe("superseded");
  });
});
