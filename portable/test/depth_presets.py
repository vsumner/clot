"""Two synthetic consumers of the public API. Only the type-level size differs."""
from depth_fixture import EDGES, member, project, solution

GAPS = {"light": 1, "heavy": 80}


def preset_source(gaps):
    base = """import {computePosition, offset, type Placement, type Strategy} from '@floating-ui/dom';
export type {Strategy} from '@floating-ui/dom';
export const place: typeof computePosition = (r,f,o) => computePosition(r,f,o);
"""
    return base + """type Gap = """ + ' | '.join(map(str, range(gaps))) + """;
type Nudge = """ + ' | '.join(map(str, range(-16, 17))) + """;
type Key = `${Placement}/${Strategy}/${Gap}/${Nudge}`;
export type Preset = {
  [K in Key]: K extends `${infer P extends Placement}/${infer S extends Strategy}/${infer G extends number}/${infer N extends number}`
    ? {key: K; placement: P; strategy: S; mainAxis: G; crossAxis: N}
    : never
}[Key];
export function select(p: Preset): typeof computePosition {
  return (r,f,o) => computePosition(r,f,{
    ...o, placement: p.placement, strategy: p.strategy,
    middleware: [offset({mainAxis: p.mainAxis, crossAxis: p.crossAxis}), ...o?.middleware ?? []]
  });
}
"""


def add_presets(files):
    edges = dict(EDGES)
    entries = []
    for name, gaps in GAPS.items():
        prefix = f"packages/{name}/"
        edges[name] = ["dom"]
        files[prefix + "package.json"] = member("@depth/" + name, "1.0.0", {"@floating-ui/dom": "workspace:^"})
        files[prefix + "tsconfig.json"] = project(edges[name])
        files[prefix + "src/index.ts"] = preset_source(gaps).encode()
        entries.append(f"""  packages/{name}:
    dependencies:
      '@floating-ui/dom':
        specifier: workspace:^
        version: link:../dom
""")
    at = b"\npackages:\n"
    assert files["pnpm-lock.yaml"].count(at) == 1
    files["pnpm-lock.yaml"] = files["pnpm-lock.yaml"].replace(at, b"\n" + "\n".join(entries).encode() + at)
    files["tsconfig.json"] = solution(edges)
    return edges
