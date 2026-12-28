# SPDX-FileCopyrightText: 2026 Stagelab Coop SCCL
# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileContributor: Ion Reguera <ion@stagelab.coop>
"""Each XSD is built once per process and shared (ClickUp 1amfwm7qc45).

Building the ``script`` schema again on every read left about 0.5 MB behind
each time: it carries an ``xs:assert``, and elementpath keeps one of its types
in a cache that never empties. These tests pin the single build, the memory it
saves, and that sharing one schema changes no result, from several threads too.
"""
import gc
import importlib
import os
import re
import shutil
import sys
import threading
import tracemalloc
from os import path

import pytest
from xmlschema import XMLSchema11
from xmlschema.validators.exceptions import XMLSchemaValidationError

from cuemsutils.create_script import create_script
from cuemsutils.helpers import new_datetime, new_uuid
from cuemsutils.xml import NetworkMap, XmlReaderWriter
from cuemsutils.xml.CMLCuemsConverter import CMLCuemsConverter

# ``cuemsutils.xml.XmlReaderWriter`` as an attribute is the class, not the module.
MODULE = importlib.import_module('cuemsutils.xml.XmlReaderWriter')
NETWORK_MAP = path.join(path.dirname(__file__), '..', 'data', 'network_map.xml')
THREADS = 8


def forget_schemas():
    getattr(MODULE, '_clear_schemas', lambda: None)()


@pytest.fixture(autouse=True)
def no_schemas_yet():
    """Start and end with nothing built, whatever ran before."""
    forget_schemas()
    yield
    forget_schemas()


@pytest.fixture
def builds(monkeypatch):
    """The schema files built, in order."""
    built = []

    def counting(source, *args, **kwargs):
        built.append(source)
        return XMLSchema11(source, *args, **kwargs)

    monkeypatch.setattr(MODULE, 'XMLSchema11', counting)
    return built


def make_script():
    """A project with a cue of every type."""
    script = create_script()
    # create_script() leaves these empty, for the browser to fill in
    script.created = script.modified = new_datetime()
    script.id = new_uuid()
    script.cuelist.id = new_uuid()
    for cue in script.cuelist.contents:
        cue['id'] = new_uuid()
    return script


def script_io(xmlfile):
    return XmlReaderWriter(schema_name='script', xmlfile=str(xmlfile))


@pytest.fixture
def project(tmp_path):
    f = tmp_path / 'project.xml'
    script_io(f).write_from_object(make_script())
    return f


@pytest.fixture
def modified_before_created(project, tmp_path):
    text, n = re.subn(r'(<(?:\w+:)?modified>)[^<]*', r'\g<1>2001-01-01T00:00:00',
                      project.read_text(encoding='utf-8'), count=1)
    assert n == 1
    f = tmp_path / 'bad.xml'
    f.write_text(text, encoding='utf-8')
    return f


# --------------------------------------------------------- one build, no growth

def test_twenty_reads_build_the_schema_once(project, builds):
    forget_schemas()  # writing the project built it
    for _ in range(20):
        script_io(project).read()
    assert len(builds) == 1


def test_each_schema_has_its_own_build(project, builds):
    forget_schemas()
    for _ in range(3):
        script_io(project).read()
        NetworkMap(NETWORK_MAP)
    assert sorted(path.basename(b) for b in builds) == ['network_map.xsd', 'script.xsd']


def test_reads_leave_nothing_behind(project):
    for _ in range(3):
        script_io(project).read()
    gc.collect()
    tracemalloc.start()
    try:
        before = tracemalloc.get_traced_memory()[0]
        for _ in range(20):
            script_io(project).read()
        gc.collect()
        left = (tracemalloc.get_traced_memory()[0] - before) / 1024 / 20
    finally:
        tracemalloc.stop()
    assert left < 20, f'{left:.1f} kB left by each read'


# ------------------------------------------------------------- the same results

def test_assert_still_refuses_before_and_after_good_reads(project, modified_before_created):
    for f, good in ((modified_before_created, False), (project, True),
                    (modified_before_created, False), (project, True)):
        if good:
            script_io(f).read()
            script_io(f).validate()
        else:
            with pytest.raises(XMLSchemaValidationError):
                script_io(f).read()
            with pytest.raises(XMLSchemaValidationError):
                script_io(f).validate()


def test_threads_get_the_results_of_a_schema_of_their_own(
        tmp_path, project, modified_before_created, builds):
    """Read, validate, refuse and write at once, the first build in the race."""
    script = make_script()
    alone = XMLSchema11(MODULE.get_pkg_schema('script'), converter=CMLCuemsConverter)
    want_read = repr(alone.to_dict(str(project), validation='strict', strip_namespaces=False))
    written = tmp_path / 'alone.xml'
    script_io(written).build_xml_from_object(script).write(
        written, encoding='utf-8', xml_declaration=True)
    alone.validate(str(written))
    want_written = written.read_bytes()
    want_map = repr(NetworkMap(NETWORK_MAP).get_dict())

    forget_schemas()
    builds.clear()
    wrong = []
    start = threading.Barrier(THREADS)

    def work(k):
        out = tmp_path / f'out{k}.xml'

        def read():
            assert repr(script_io(project).read()) == want_read

        def refuse():
            with pytest.raises(XMLSchemaValidationError):
                script_io(modified_before_created).validate()

        def write():
            script_io(out).write_from_object(script)
            assert out.read_bytes() == want_written

        def network_map():
            assert repr(NetworkMap(NETWORK_MAP).get_dict()) == want_map

        jobs = [read, refuse, write, network_map]
        start.wait()
        for i in range(12):
            job = jobs[(i + k) % len(jobs)]
            try:
                job()
            except BaseException as e:  # pytest.fail is not an Exception
                wrong.append((k, job.__name__, repr(e)[:200]))

    interval = sys.getswitchinterval()
    sys.setswitchinterval(1e-5)
    try:
        threads = [threading.Thread(target=work, args=(k,)) for k in range(THREADS)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
    finally:
        sys.setswitchinterval(interval)

    assert wrong == []
    assert len(builds) == 2  # script and network_map, one each


def test_a_foreign_namespace_does_not_change_the_shared_schema(project, tmp_path):
    """``ui_properties`` takes anything. For a namespace it knows, xmlschema
    would import one more schema into the shared one, under the other threads.
    """
    text, n = re.subn(r'<((?:\w+:)?ui_properties)\b',
                      r'<\1 xmlns:xl="http://www.w3.org/1999/xlink" xl:href="a"',
                      project.read_text(encoding='utf-8'), count=1)
    assert n == 1
    foreign = tmp_path / 'foreign.xml'
    foreign.write_text(text, encoding='utf-8')
    shared = script_io(project).schema_object
    before = set(shared.maps.namespaces)
    script_io(foreign).read()
    assert script_io(foreign).schema_object is shared
    assert set(shared.maps.namespaces) == before


# ------------------------------------------------------- a schema file replaced

def test_a_schema_replaced_on_the_disk_is_read_again(tmp_path, builds):
    """nodeconf brings its own schema, and its package does not restart it."""
    xsd = tmp_path / 'network_map.xsd'
    shutil.copy(MODULE.get_pkg_schema('network_map'), xsd)
    NetworkMap(NETWORK_MAP, schema_name=str(xsd))
    NetworkMap(NETWORK_MAP, schema_name=str(xsd))
    assert len(builds) == 1

    # Same size, and a date in the past, as a package manager leaves it.
    text = xsd.read_text(encoding='utf-8')
    assert 'name="CuemsNetworkMap"' in text
    xsd.write_text(text.replace('name="CuemsNetworkMap"', 'name="CuemsNetworkMaX"'),
                   encoding='utf-8')
    os.utime(xsd, (1_000_000_000, 1_000_000_000))
    with pytest.raises(XMLSchemaValidationError):
        NetworkMap(NETWORK_MAP, schema_name=str(xsd))
    assert len(builds) == 2


def test_a_broken_schema_is_not_kept(tmp_path, builds):
    xsd = tmp_path / 'network_map.xsd'
    good = path.join(path.dirname(MODULE.__file__), 'schemas', 'network_map.xsd')
    xsd.write_text('<broken', encoding='utf-8')
    for _ in range(2):
        with pytest.raises(Exception):
            NetworkMap(NETWORK_MAP, schema_name=str(xsd))
    shutil.copy(good, xsd)
    NetworkMap(NETWORK_MAP, schema_name=str(xsd))
    assert len(builds) == 3


def test_a_missing_schema_is_still_an_error():
    with pytest.raises(FileNotFoundError):
        XmlReaderWriter(schema_name='no_such_schema', xmlfile=None)
