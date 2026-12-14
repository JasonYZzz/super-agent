// Run in the source deck's own 1920 × 1080 layout. Measure before hiding text so
// the original browser still paints all gradients, shadows and decorative layers.
() => {
    const root = document.querySelector('.imported-theme-root');
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    const lines = [];
    const gradients = new Set();
    const range = document.createRange();
    for (let node; (node = walker.nextNode());) {
        const el = node.parentElement;
        if (!node.data.trim() || el.closest('style,script,defs')) continue;
        const css = getComputedStyle(el);
        if (css.visibility === 'hidden' || css.display === 'none') continue;
        let opacity = 1;
        for (let e = el; e !== root; e = e.parentElement) opacity *= getComputedStyle(e).opacity;
        if (!opacity) continue;
        const fill = el instanceof SVGElement ? css.fill : css.color;
        const channels = fill.match(/[\d.]+/g)?.map(Number) || [];
        if (channels.length < 3) continue;
        let color = channels.slice(0, 3);
        if (channels[3] === 0 || css.backgroundClip === 'text') {
            let owner = el;
            while(owner !== root && getComputedStyle(owner).backgroundClip !== "text") owner = owner.parentElement;
            if (owner !== root) gradients.add(owner);
            const stop = getComputedStyle(owner).backgroundImage.match(/rgb\(([^)]+)\)/);
            if (stop) color = stop[1].split(',').map(Number);
            else if (channels[3] === 0) continue;
        } else opacity *= channels[3] ?? 1;
        const font = parseFloat(css.fontSize);
        const weight = parseInt(css.fontWeight) >= 600 ? 700 : 400;
        const mono = /mono/i.test(css.fontFamily);
        const push = (str, box) => {
            if (!str.trim() || box.width < 1 || box.height < 1 || box.x >= 1920 || box.y >= 1080
                    || box.right < 0 || box.bottom < 0) return;
            const size = Math.min(box.height * 0.94, font);
            lines.push({
                text: css.textTransform === 'uppercase' ? str.toUpperCase() : str,
                x: box.x / 1.5, y: (box.y + box.height / 2 + size * .35) / 1.5,
                width: box.width / 1.5, size: size / 1.5, weight, mono, opacity,
                color: '#' + color.map(c => Math.round(c).toString(16).padStart(2, '0')).join('').toUpperCase(),
            });
        };
        range.selectNodeContents(node);
        if (range.getClientRects().length <= 1 || el instanceof SVGElement) {
            push(node.data, range.getBoundingClientRect());
        } else {
            let start = 0, top;
            for (let i = 0; i <= node.length; i++) {
                range.setStart(node, i);
                range.setEnd(node, Math.min(i + 1, node.length));
                const y = range.getBoundingClientRect().top;
                if (i === node.length || (i && Math.abs(y - top) > 2)) {
                    range.setStart(node, start);
                    range.setEnd(node, i);
                    push(node.data.slice(start, i), range.getBoundingClientRect());
                    start = i;
                }
                top = y;
            }
        }

    }
    for (const owner of gradients) owner.style.backgroundImage = 'none';
    const hide = document.createElement('style');
    hide.textContent = '.imported-theme-root *{-webkit-text-fill-color:transparent!important;text-shadow:none!important;-webkit-text-stroke:0!important}.imported-theme-root svg text{visibility:hidden!important}';
    document.head.append(hide);
    return lines;
}
