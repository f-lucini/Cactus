/**
 * The cactus logo, in colour: the sidebar's brand, the server status pages
 * and the documentation's first page. A cactus on a cloud, in a shield; the
 * drawing for 40-64 px of api/assets/cactus.svg with the spines of the full
 * icon (ui/vscode-extension/media/icon.svg), the viewBox cropped to the shield.
 */
export function Logo({ size = 24 }: { size?: number }) {
  // The shield is 72 wide and 90 high: the width follows the height.
  const width = Math.round(size * (72 / 90));
  return (
    <svg width={width} height={size} viewBox="14 5 72 90" aria-hidden="true" style={{ display: 'block', flexShrink: 0 }}>
      <path d="M50,5 L14,17 V45 C14,70 30,86 50,95 Z" fill="#FDB51D" />
      <path d="M50,5 L86,17 V45 C86,70 70,86 50,95 Z" fill="#FD9122" />
      <g transform="translate(50,48) scale(0.76) translate(-50,-51.5)">
        <path d="M41,50 H36 Q30,50 30,44 V34" fill="none" stroke="#14643F" strokeWidth={10} strokeLinecap="round" />
        <path d="M59,42 H64 Q70,42 70,36 V25" fill="none" stroke="#54A242" strokeWidth={10} strokeLinecap="round" />
        <path d="M50,12 A9,9 0 0 0 41,21 V84 H50 Z" fill="#14643F" />
        <path d="M50,12 A9,9 0 0 1 59,21 V84 H50 Z" fill="#54A242" />
        <path d="M43,26 l-5,-4 M57,34 l5,-4 M43,42 l-5,-4 M57,54 l5,-3 M43,62 l-5,-3 M28,38 l-5,-3 M72,31 l5,-3" fill="none" stroke="#FFF1D6" strokeWidth={2.4} strokeLinecap="round" />
        <circle cx={32} cy={83} r={6.5} fill="#FFFFFF" />
        <path d="M50,69 A14,14 0 0 0 36,83 V86 H50 Z" fill="#FFFFFF" />
        <path d="M50,82 H30.5 A4.5,4.5 0 0 0 30.5,91 H50 Z" fill="#FFFFFF" />
        <circle cx={68} cy={82} r={7.5} fill="#FFE3B8" />
        <path d="M50,69 A14,14 0 0 1 64,83 V86 H50 Z" fill="#FFE3B8" />
        <path d="M50,82 H69.5 A4.5,4.5 0 0 1 69.5,91 H50 Z" fill="#FFE3B8" />
      </g>
    </svg>
  );
}
