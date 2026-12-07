import { shouldHandleSpaClick } from '../../components/Common';
import { CoverageText } from '../market/MarketDisplay';
import { candidateSlots, publicationLink, type LeaderDisplay, type PublicationSelection } from '../market/model';
import type { RoleCandidate } from './types';
import type { OpenSecurity } from './RoleLists';

const componentNames: Record<string, string> = { change_ratio: '涨幅', turnover: '换手', amount: '成交额' };
export function CandidateCards({ candidates, display, selection, approved, open, unavailableReason }: {
  candidates: RoleCandidate[]; display: LeaderDisplay | null; selection: PublicationSelection;
  approved: boolean; open?: OpenSecurity; unavailableReason?: string | null;
}) {
  if (!approved) return <p className="muted">规则尚未批准，不展示候选卡片；展示分不批准角色版本。</p>;
  return <>
    <p className="muted">三候选速览：保留原角色顺序与并列名次；完整候选见下表。展示分不是胜率，不改变角色资格。</p>
    <div className="market-v21-candidates" aria-label="三候选速览">
      {candidateSlots(candidates, display).map((slot, index) => <article key={index} aria-label={`候选槽位 ${index + 1}`}>
        {!slot.candidate ? <><h3>候选空缺</h3><p className="muted">当前发布没有第 {index + 1} 个真实候选，不从评分池补选。</p></> : <>
          <h3><a href={publicationLink(selection, { sector: slot.candidate.sector_id, security: slot.candidate.security_id })}
            onClick={event => {
              if (open && shouldHandleSpaClick(event)) {
                event.preventDefault(); open(slot.candidate!.security_id, slot.candidate!.sector_id, event.currentTarget);
              }
            }}>{slot.candidate.name || slot.candidate.security_id}</a></h3>
          <p>{slot.candidate.security_id} · {slot.candidate.sector_id}</p>
          <p>{slot.tied ? '并列 ' : '名次 '}{slot.candidate.rank} · 板数 {slot.candidate.boards ?? '未知'}</p>
          <p>{slot.display?.score != null ? <>展示分 <strong>{slot.display.score}</strong> / 100</>
            : <>展示分不可用 · {slot.display?.reason || slot.topic?.reason || unavailableReason || (display ? '评分池缺少此候选' : '归档不可用')}</>}</p>
          {slot.topic && <p className="muted"><CoverageText coverage={slot.topic.coverage} /></p>}
          {slot.display?.score != null && <details>
            <summary>查看评分分解</summary>
            <p className="muted">100 × (0.40 × 涨幅分位 + 0.30 × 换手分位 + 0.30 × 成交额分位)；完整题材池平均秩，保留归档精度。</p>
            <dl>{Object.entries(slot.display.components).map(([key, component]) => <div key={key}>
              <dt>{componentNames[key]}</dt>
              <dd>原值 {component.raw}<br />分位 {component.percentile}<br />权重 {component.weight}<br />贡献 {component.contribution}</dd>
            </div>)}</dl>
            <small>{display?.rule_version} · 不重分配缺项权重</small>
          </details>}
        </>}
      </article>)}
    </div>
  </>;
}
