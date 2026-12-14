// The destination uses PowerPoint-safe fonts. Measure the actual SVG text
// rather than assuming CSS letter spacing and browser fallback fonts transfer.
(lines) => {
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    document.body.replaceChildren(svg);
    const items = lines.map(line => {
        const node = document.createElementNS(svg.namespaceURI, "text");
        node.textContent = line.text.trim();
        node.setAttribute("font-weight", line.weight);
        node.setAttribute("font-family", (line.mono ? "Consolas" : "Arial") +
            ", PingFang SC, Microsoft YaHei, sans-serif");
        svg.appendChild(node);
        return {node, line, cy: line.y - line.size * .35};
    });
    for (let pass = 0; pass < 16; pass++) {
        for (const {node,line} of items) {
            node.setAttribute("font-size", line.size.toFixed(1));
        }
        let changed = false;
        for (const item of items) {
            const {line, node, cy} = item;
            const box = node.getBBox();
            line.y = cy - box.y - box.height / 2;
            item.box = {x:line.x, y:cy-box.height/2, w:box.width, h:box.height};
            item.scale = Math.min(1, (line.width + 0.5) / box.width);
        }
        for (const [i,a] of items.entries()) {
            for (const b of items.slice(0,i)) {
                const [u,v] = [a.box,b.box];
                const h = Math.min(u.y+u.h,v.y+v.h) - Math.max(u.y,v.y);
                const w = Math.min(u.x+u.w,v.x+v.w) - Math.max(u.x,v.x);
                if (w <= .3 || h <= .3) continue;
                if (Math.abs(a.cy-b.cy) < Math.max(u.h,v.h)*.48) {
                    const left = u.x < v.x ? a : b;
                    left.scale = Math.min(left.scale, (Math.abs(u.x-v.x)-.5)/left.box.w);
                } else {
                    const larger = u.h > v.h ? a : b;
                    larger.scale = Math.min(larger.scale,1-(h+1)*2/larger.box.h);
                }
            }
        }
        for (const {line,scale} of items) {
            if (scale >= .995) continue;
            const next = Math.max(6, Math.floor(line.size*Math.max(.85,scale)*10)/10);
            if (next < line.size) {
                line.size=next;
                changed=true;
            }
        }
        if (!changed) return lines;
    }
    throw Error("Could not fit text in source layout");
}
