interface ContainerFillBarProps {
  capacityMode: string
  containerType: string
  fillRatio: number
  totalCbm: number
  fillStatus: string
}

export function ContainerFillBar({
  capacityMode,
  containerType,
  fillRatio,
  totalCbm,
  fillStatus,
}: ContainerFillBarProps) {
  const isCbm = capacityMode === 'BOOKING_CBM'
  const maxScale = isCbm ? (containerType === '40GP' ? 68 : 78) : 1.15
  const current = isCbm ? totalCbm : fillRatio
  const pct = Math.min(100, Math.max(2, (current / maxScale) * 100))

  const [bandMin, bandMax] = isCbm
    ? containerType === '40GP'
      ? [56.5, 58.5]
      : [66.5, 68.0]
    : containerType === '40GP'
      ? [0.95, 1.02]
      : [0.96, 1.025]

  const bandLeft = (bandMin / maxScale) * 100
  const bandWidth = ((bandMax - bandMin) / maxScale) * 100

  const barColor =
    fillStatus === 'OPTIMAL'
      ? 'var(--emerald-600)'
      : fillStatus === 'OVERFILLED'
        ? 'var(--crimson-600)'
        : 'var(--amber-600)'

  return (
    <div className="fill-bar-wrap">
      <div className="fill-bar-labels num">
        <span style={{ fontWeight: 600, color: barColor }}>
          满柜系数 {(fillRatio * 100).toFixed(1)}% ({fillRatio.toFixed(3)})
        </span>
        <span>{totalCbm.toFixed(2)} CBM</span>
      </div>
      <div className="fill-bar-track" title={`目标区间: ${bandMin} – ${bandMax}`}>
        <div
          className="fill-bar-band"
          style={{ left: `${bandLeft}%`, width: `${Math.max(bandWidth, 3)}%` }}
        />
        <div className="fill-bar-fill" style={{ width: `${pct}%`, background: barColor }} />
      </div>
      <div className="fill-bar-labels num" style={{ fontSize: 10.5, color: 'var(--ink-400)' }}>
        <span>{isCbm ? '订舱 CBM 模式' : '满柜系数模式 (∑q/C)'}</span>
        <span>
          目标 {bandMin}–{bandMax}
          {isCbm ? ' CBM' : ''}
        </span>
      </div>
    </div>
  )
}
