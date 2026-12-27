"""A public-derived extension with two terminal consumers and a deeper fallback."""
import json

from live_checks import call
from ts_fixture import MIRROR, TOOLS, invoke, sha, write


def extend(original, token, deep):
    files = dict(original)
    lock = original["pnpm-lock.yaml"].decode()
    importers = []
    for name, edges in (("package-c", ["package-a"] if deep else []), ("package-d", ["package-a", "package-c"])):
        prefix = "packages/" + name + "/"
        template = "packages/package-a/"
        meta = json.loads(original[template + "package.json"])
        meta["name"] = name
        config = json.loads(original[template + "tsconfig.json"])
        config["references"] = [dict(path="../" + dep) for dep in edges]
        section = ["  packages/" + name + ":"]
        if edges:
            del meta["devDependencies"]
            meta["dependencies"] = {dep: "workspace:*" for dep in edges}
            section.append("    dependencies:")
            for dep in edges:
                section.extend([f"      {dep}:", "        specifier: workspace:*", f"        version: link:../{dep}"])
        else:
            section.extend(["    devDependencies:", "      typescript:", "        specifier: ^5.8.3", "        version: 5.8.3"])
        importers.append("\n".join(section))
        for path, value in (("package.json", meta), ("tsconfig.json", config)):
            files[prefix + path] = json.dumps(value).encode()
    lock = lock.replace("\npackages:\n", "\n" + "\n\n".join(importers) + "\n\npackages:\n")
    files["pnpm-lock.yaml"] = lock.encode()
    root = json.loads(files["tsconfig.json"])
    root["references"].extend([dict(path="./packages/package-" + k) for k in "cd"])
    files["tsconfig.json"] = json.dumps(root).encode()
    c = "import {foo} from 'package-a';\n" if deep else ""
    body = "foo(); " if deep else ""
    files["packages/package-c/src/index.ts"] = (
        c + "export function tag() { " + body + "return '" + token + "' as const; }\n").encode()
    files["packages/package-d/src/index.ts"] = (
        b"import {foo} from 'package-a';\nimport {tag} from 'package-c';\n"
        b"export function pick() { foo(); return tag(); }\n")
    return files


def multiple_consumers(run, native, original, initial):
    before = None
    for token, deep in (("red", False), ("tan", False), ("ash", True)):
        files = extend(original, token, deep)
        control = write(run.work / ("control-" + token), files)
        native.install(control, files)
        native.build(control)
        project = write(run.work / ("multiple-" + token), files)
        call(run, "install", project, "--live", "--mirror", MIRROR)
        native.build(project)
        call(run, "install", project, "--frozen", "--mirror", MIRROR)
        ci = call(run, "proof", project, "--live", "--compare-ci")["ci"]
        assert len(ci["artifacts"]) == 24
        for root in (control, project, project / ".clot-ci"):
            observed = {str(p.relative_to(root)): sha(p.read_bytes()) for name in "abcd"
                        for p in (root / ("packages/package-" + name + "/dist")).rglob("*") if p.is_file()}
            assert observed == ci["artifacts"]
            assert f'pick(): "{token}"' in (root / "packages/package-d/dist/index.d.ts").read_text()
            main = "import {pick} from './packages/package-d/dist/index.js'; console.log(pick())"
            result = invoke(root, [TOOLS / "node", "--input-type=module", "-e", main], native.env)
            assert result.splitlines() == ["Hello, World!"] * (1 + deep) + [token]
        paths = ci["outputs"]
        assert paths["package-a"] == initial["package-a"]
        if deep:
            assert not any(k.startswith("compile:") for k in paths)
            assert len(set(paths.values())) == len(paths)
        else:
            assert paths["compile:package-b"] == initial["compile:package-b"]
            assert paths["root"] == paths["package-b"] == paths["package-d"]
            if before:
                for key in ("package-c", "compile:package-d", "root"):
                    assert paths[key] != before[key]
            before = paths
    print("Two consumers tracked their own direct declarations. A deeper reference used full project outputs.")
