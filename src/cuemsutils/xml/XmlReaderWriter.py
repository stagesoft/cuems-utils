# SPDX-FileCopyrightText: 2026 Stagelab Coop SCCL
# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileContributor: Ion Reguera <ion@stagelab.coop>
""" For the moment it works with pip3 install xmlschema==1.2.2
 """
from os import path, stat
from threading import Lock
from xmlschema import XMLSchema11, XMLSchemaConverter
from xml.etree.ElementTree import ElementTree

from deprecated import deprecated
from .CMLCuemsConverter import CMLCuemsConverter
from .Parsers import CuemsParser
from .XmlBuilder import XmlBuilder
from ..log import logged

@logged
def get_pkg_schema(schema_name: str):
    """Get the schema file from package resources"""
    schemas_dir = path.join(path.dirname(__file__), 'schemas')
    if not schema_name[len(schema_name)-4:] == '.xsd':
        schema_name = schema_name + '.xsd'
    schema = path.join(schemas_dir, schema_name)
    if not path.isfile(schema):
        raise FileNotFoundError(f"Schema file {schema_name} not found")
    return schema

# (path, converter) -> (date and size of the file, schema)
_schemas = {}
_schemas_lock = Lock()

def get_schema(schema_path: str, converter=None) -> XMLSchema11:
    """The schema of an XSD file, built once per process and shared.

    Do not change the returned object: every reader and writer uses it.

    Building it on each read left about 0.5 MB behind for ``script``, whose
    ``xs:assert`` ends in an elementpath cache that never empties. The lock
    covers the build, so threads that arrive together build one, not several.
    A file replaced on the disk is read again.
    """
    key = (schema_path, converter)
    with _schemas_lock:
        info = stat(schema_path)
        version = (info.st_mtime_ns, info.st_size)
        kept = _schemas.get(key)
        if kept is None or kept[0] != version:
            # use_fallback=False: else a file that uses a namespace xmlschema
            # knows (xlink...) makes a read import one more schema into this
            # one, while other threads read with it.
            kept = (version, XMLSchema11(
                schema_path, converter=converter, use_fallback=False))
            _schemas[key] = kept
        return kept[1]

def _clear_schemas():
    """Forget every schema built (for the tests)."""
    with _schemas_lock:
        _schemas.clear()

class CuemsXml():
    def __init__(self, schema_name, xmlfile, namespace={'cms':'https://stagelab.coop/cuems/'}, xml_root_tag='CuemsProject'):
        # Needed to implement to_dict respecting array elements
        self.converter = CMLCuemsConverter
        self.namespace = namespace
        self.schema = schema_name
        self.xmlfile = xmlfile
        self.xml_root_tag = xml_root_tag
    
    @property
    def schema(self):
        return self._schema

    @schema.setter
    def schema(self, name):
        self._schema = get_pkg_schema(name)
        self.schema_object = get_schema(self.schema, self.converter)

    @property
    def xmlfile(self):
        return self._xmlfile

    @xmlfile.setter
    def xmlfile(self, path):
        self._xmlfile = path
            
    def validate(self):
        return self.schema_object.validate(self.xmlfile)

class XmlReaderWriter(CuemsXml):
    def write(self, xml_data: ElementTree):
        self.schema_object.validate(xml_data)
        xml_data.write(
            self.xmlfile,
            encoding = "utf-8",
            xml_declaration = True
        )

    def write_from_dict(self, project_dict):
        project_object = CuemsParser(project_dict).parse()
        self.write_from_object(project_object)

    def build_xml_from_object(self, project_object):
        """Build XML data from a project object"""
        xml_data = XmlBuilder(
            project_object,
            namespace=self.namespace,
            xsd_path=self.schema,
            xml_root_tag=self.xml_root_tag
        ).build()
        return xml_data

    def write_from_object(self, project_object):
        """Write a project object to an XML file"""
        xml_data = self.build_xml_from_object(project_object)
        self.write(xml_data)

    def validate_object(self, project_object):
        """Validate a project object against the schema"""
        xml_data = self.build_xml_from_object(project_object)
        return self.schema_object.validate(xml_data)

    def read(self, **kwargs):
        return self.schema_object.to_dict(
            self.xmlfile,
            validation = 'strict',
            strip_namespaces = False,
            **kwargs
        )

    def read_to_objects(self):
        xml_dict = self.read()
        return CuemsParser(xml_dict).parse()

@deprecated(
    reason="Use XmlReaderWriter instead",
    version="0.0.7"
)
class XmlWriter(XmlReaderWriter):
    pass

@deprecated(
    reason="Use XmlReaderWriter instead",
    version="0.0.7"
)
class XmlReader(XmlReaderWriter):
    pass
