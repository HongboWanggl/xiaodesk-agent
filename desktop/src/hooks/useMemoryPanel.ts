/**
 * 记忆看板状态：加载、刷新、增删温记忆。
 */

import { useCallback, useEffect, useState } from "react";
import { deleteWarmFact, fetchMemoryStatus, upsertWarmFact } from "../services/api";
import type { MemoryStatus } from "../types/memory";

export function useMemoryPanel(open: boolean) {
  const [status, setStatus] = useState<MemoryStatus | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [newKey, setNewKey] = useState("");
  const [newValue, setNewValue] = useState("");
  const [saving, setSaving] = useState(false);

  const reload = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const data = await fetchMemoryStatus();
      setStatus(data);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (open) {
      void reload();
    }
  }, [open, reload]);

  const handleAddFact = useCallback(async () => {
    const key = newKey.trim();
    const value = newValue.trim();
    if (!key || !value) return;
    setSaving(true);
    setError(null);
    try {
      await upsertWarmFact({ key, value });
      setNewKey("");
      setNewValue("");
      await reload();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setSaving(false);
    }
  }, [newKey, newValue, reload]);

  const handleDeleteFact = useCallback(
    async (key: string) => {
      setError(null);
      try {
        await deleteWarmFact(key);
        await reload();
      } catch (e) {
        setError(e instanceof Error ? e.message : String(e));
      }
    },
    [reload],
  );

  return {
    status,
    loading,
    error,
    newKey,
    setNewKey,
    newValue,
    setNewValue,
    saving,
    reload,
    handleAddFact,
    handleDeleteFact,
  };
}
