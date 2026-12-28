from collections import Counter
import json
import os
from pathlib import Path
import re
import shutil
import stat

from host import Checkout, STORE, admitted, check_live, encode, owned, unique, write
from inputs import digest, read, require
from pnpm_workspace import FILE, MEMBER_FILES, inode

GENERATION = re.compile(r"\.generation-[0-9a-f]{24}")
LIVE = re.compile(r"\.live-[0-9a-f]{64}")


def private(path):
    st = path.lstat()
    require(stat.S_ISDIR(st.st_mode) and st.st_uid == os.geteuid() and stat.S_IMODE(st.st_mode) == 0o700,
            "expected a private workspace directory")


def retire(bay):
    """Remove only private generations with no selector linked into a checkout."""
    private(bay)
    require(bay.name == ".live-" + digest(read(bay / "owner")), "wrong workspace owner")
    for gen in list(bay.iterdir()):
        if re.fullmatch(r"\.retired-[0-9a-f]{24}", gen.name):
            private(gen)
            shutil.rmtree(gen)
            continue
        if not GENERATION.fullmatch(gen.name):
            continue
        private(gen)
        selector = gen / "selector"
        if not os.path.lexists(selector):
            if not os.listdir(gen):
                gen.rmdir()
            continue
        require(selector.is_symlink() and os.readlink(selector) == str(gen / "view"), "foreign selector")
        switch = gen / "switch"
        staged = os.path.lexists(switch) and inode(switch) == inode(selector)
        if selector.lstat().st_nlink == 1 + int(staged):
            shutil.rmtree(gen.rename(unique(bay, "retired")))


def empty_marker(bay):
    marker = bay / "owner"
    if not os.path.lexists(marker):
        return False
    info = marker.lstat()
    return stat.S_ISREG(info.st_mode) and info.st_size == 0 and info.st_nlink == 1 and os.listdir(bay) == ["owner"]


def prune_views(directory):
    for bay in directory.iterdir():
        if (LIVE.fullmatch(bay.name) and not bay.is_symlink() and (bay / "owner").is_file()
                and not empty_marker(bay)):
            retire(bay)
            for template in bay.glob("bridge-*"):
                if template.is_symlink() and template.lstat().st_nlink == 1:
                    template.unlink()
            if set(os.listdir(bay)) == {"owner"}:
                (bay / "owner").unlink()
                bay.rmdir()


def checkout_slot(gen):
    return Path(".clot") / gen.name


def routes(project, gen, graph, previous=None):
    spec, = graph.get("solution") or graph["workspace"]
    require(spec["mode"] == "live", "not a live workspace")
    zones = {z["id"]: z for z in graph["zones"]}
    local = gen / "view/.clot"
    base = previous or project
    source = base / "node_modules" / checkout_slot(gen)
    links = {gen / "view" / checkout_slot(gen): base}
    if "solution" in graph:
        from typescript import live_routes
        return links | live_routes(graph, gen, source), {}
    copies = {}

    def location(node):
        if node["packages"]["adapter"] == FILE:
            return gen / "lease" / node["id"]
        if node["origin"] != node["id"]:
            return gen / "copies" / node["id"]
        return source / node["origin"]

    for key, zone in zones.items():
        if zone["packages"]["adapter"] == FILE or key == graph["entry"]:
            continue
        if key == zone["origin"]:
            slots = local / key
        else:
            folder = location(zone)
            slots = folder / "node_modules"
            for name in MEMBER_FILES:
                copies[folder / name] = project / zone["origin"] / name
        for edge in zone["imports"]:
            links[slots / edge["name"]] = location(zones[edge["target"]])
    if spec["reader"] not in zones:
        links[local / spec["reader"] / spec["peer"]] = gen / "lease" / ("pin-" + spec["anchor"])
    return links, copies


def check_contents(gen, paths):
    inventory = set(paths)
    for path in paths:
        for parent in path.parents:
            if parent == gen:
                break
            inventory.add(parent)
    actual = set()

    def visit(folder):
        for p in folder.iterdir():
            require(p in inventory, "unexpected workspace route")
            actual.add(p)
            if not p.is_symlink() and p.is_dir():
                visit(p)

    visit(gen)
    require(actual == inventory, "missing workspace route")


class LiveCheckout(Checkout):
    def __init__(self, given, project, held, directory, graph):
        self.identity = encode(inode(project))
        self.previous = None
        self.bay = directory / (".live-" + digest(self.identity))
        super().__init__(given, project, held, directory, graph)

    def prior(self):
        if not os.path.lexists(self.link):
            return None
        require(self.link.is_symlink(), "foreign workspace node_modules")
        gen = Path(os.readlink(self.link)).parent
        require(gen.parent == self.bay and GENERATION.fullmatch(gen.name), "foreign or moved workspace")
        private(self.bay)
        private(gen)
        require(read(self.bay / "owner") == self.identity and os.readlink(self.link) == str(gen / "view")
                and inode(self.link) == inode(gen / "selector") and self.link.lstat().st_nlink == 2,
                "foreign workspace selector")
        return gen

    def bridges(self, create=False, allow_missing=False):
        changed = False
        for name in self.graph.files:
            if name == "root":
                continue
            destination = self.project / name / "node_modules"
            origin = Path(name)
            template = self.bay / ("bridge-" + origin.name)
            route = "../" * len(origin.parts) + "node_modules/.clot/" + origin.name
            if not os.path.lexists(destination):
                if allow_missing:
                    continue
                require(create, "missing workspace bridge, rerun install --live")
                if not os.path.lexists(template):
                    template.symlink_to(route)
                require(template.is_symlink() and os.readlink(template) == route and template.lstat().st_nlink == 1,
                        "foreign workspace bridge template")
                os.link(template, destination, follow_symlinks=False)
                changed = True
            require(destination.is_symlink() and template.is_symlink() and os.readlink(destination) == route
                    and inode(destination) == inode(template) and template.lstat().st_nlink == 2,
                    "foreign or missing workspace bridge")
        return changed

    def inspect_view(self, gen, graph, active, previous=None):
        links, copies = routes(self.project, gen, graph, previous)
        files = gen / "inodes.json"
        expected = [*links, *copies, files, gen / "lease", gen / "selector"]
        if not active:
            expected.append(gen / "switch")
        check_contents(gen, expected)
        for path, target in links.items():
            if target is None:
                require(path.is_dir() and not path.is_symlink(), "missing empty workspace directory")
                continue
            require(path.is_symlink() and os.readlink(path) == str(target), "wrong workspace route")
            if active and previous is None:
                require(path.is_dir(), "broken workspace route")
        observed = {}
        stale = False
        for path, source in copies.items():
            require(stat.S_ISREG(path.lstat().st_mode), "invalid injected file")
            observed[str(path.relative_to(gen))] = inode(path)
            stale |= inode(path) != inode(source)
        require(read(files) == encode(observed), "foreign injected workspace file")
        return stale, Counter(observed.values())

    def aliases(self, counts):
        for name, member in self.graph.files.items():
            if name == "root":
                continue
            for key, identity in member["ids"].items():
                path = self.project / name / key
                require(inode(path) == identity and path.lstat().st_nlink == 1 + counts[identity],
                        "unexpected workspace file alias or replacement")

    def inspect_old(self):
        if self.old is None:
            return None, False, Counter()
        tree = owned(self.directory, self.old / "lease")
        require(tree is not None, "missing workspace lease")
        graph = json.loads(read(tree / ".clot-plan.json", 4 << 20))
        require(("solution" in graph) == ("solution" in self.graph.product), "workspace kind changed")
        require({z["origin"] for z in graph["zones"]} <= self.graph.files.keys(), "cannot remove live members in place")
        stale, counts = self.inspect_view(self.old, graph, True, self.previous)
        return tree, stale or self.previous is not None, counts

    def bound_path(self, gen):
        path = Path(os.readlink(gen / "view" / checkout_slot(gen)))
        require(path.is_absolute(), "invalid source location")
        return path

    def prepare(self, relink):
        if self.old is not None:
            bound = self.bound_path(self.old)
            if bound != self.project:
                require(relink, "moved workspace, rerun install --live --relink")
                self.previous = bound
        if not os.path.lexists(self.bay):
            self.bay.mkdir(mode=0o700)
        private(self.bay)
        marker = self.bay / "owner"
        if empty_marker(self.bay):
            marker.unlink()
        if not os.path.lexists(marker):
            require(not os.listdir(self.bay), "foreign workspace state")
            write(self.directory, marker, self.identity)
        require(read(marker) == self.identity, "wrong workspace state")
        retire(self.bay)
        self.bridges(allow_missing=True)
        self.aliases(self.inspect_old()[2])

    def stage(self, gen, row):
        graph = self.graph.product
        os.link(admitted(self.directory, row), gen / "lease", follow_symlinks=False)
        links, copies = routes(self.project, gen, graph)
        for path, target in links.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            if target is None:
                path.mkdir()
            else:
                path.symlink_to(target)
        identities = {}
        for path, source in copies.items():
            os.link(source, path, follow_symlinks=False)
            identities[str(path.relative_to(gen))] = inode(path)
        (gen / "inodes.json").write_bytes(encode(identities))
        os.link(gen / "selector", gen / "switch", follow_symlinks=False)

    def install(self, row):
        self.before_admission()
        tree, stale, current = self.inspect_old()
        if tree == STORE / row["root"] and not stale:
            self.aliases(current)
            return self.bridges(create=True)
        self.bridges(create=True)
        gen = unique(self.bay, "generation")
        gen.mkdir(mode=0o700)
        try:
            (gen / "selector").symlink_to(gen / "view")
            self.stage(gen, row)
            stale, added = self.inspect_view(gen, self.graph.product, False)
            require(not stale and owned(self.directory, gen / "lease") == STORE / row["root"],
                    "staged workspace changed")
            self.bridges()
            self.aliases(current + added)
            self.before_admission()
            require(inode(gen / "switch") == inode(gen / "selector")
                    and os.readlink(gen / "switch") == str(gen / "view"), "staged selector changed")
            (gen / "switch").replace(self.link)
        finally:
            retire(self.bay)
        return True

    def confirm(self, row, operation):
        self.recheck(published=operation == "group publication")
        admitted(self.directory, row)
        active = self.prior()
        require(active and owned(self.directory, active / "lease") == STORE / row["root"],
                "wrong live workspace backing")
        require(self.bound_path(active) == self.project, "moved workspace, rerun install --live --relink")
        self.old = active
        self.bridges()
        stale, counts = self.inspect_view(active, self.graph.product, True)
        require(not stale, "injected workspace changed, refresh with install --live")
        self.aliases(counts)

    def proof(self, row):
        self.confirm(row, "proof")
        result = check_live(self.directory, self.old / "lease", self.graph.current, self.graph.plan, row, self.recheck)
        self.confirm(row, "proof")
        return result
