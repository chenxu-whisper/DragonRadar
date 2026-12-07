import { useRef, useState } from 'react';
import { localRepository } from '../../repositories/local/repository';
import { bulkWatch } from './watch';
import type { ResultRow } from './types';
export default function LocalWatchButton({ rows, snapshot, date, done }: {
  rows: ResultRow[]; snapshot: string; date: string; done: () => void;
}) {
  const [busy, setBusy] = useState(false), [message, setMessage] = useState('');
  const command = useRef<{ signature: string; key: string } | null>(null);
  const save = async () => {
    const signature = JSON.stringify([rows.map(row => row.security_id), snapshot, date]);
    if (command.current?.signature !== signature) command.current = { signature, key: crypto.randomUUID() };
    setBusy(true); setMessage('');
    try {
      await bulkWatch(localRepository, rows, snapshot, date, command.current.key);
      setMessage(`已加入 ${rows.length} 个本地自选`); done(); command.current = null;
    } catch (error) { setMessage(error instanceof Error ? error.message : '本地写入失败，选择已保留'); }
    finally { setBusy(false); }
  };
  return <span><button disabled={busy || rows.length === 0} onClick={() => void save()}>批量加自选 ({rows.length})</button>
    {message && <span role="status">{message}</span>}</span>;
}
