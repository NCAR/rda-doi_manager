import json
import os
import psycopg2
import requests
import sys
import time

try:
    from . import local_settings as settings
except Exception:
    pass

from lxml import etree as ElementTree

from libpkg.metaformats import datacite_4
from libpkg.unixutils import make_tempdir, remove_tempdir, sendmail


def on_crash(exctype, value, traceback):
    if DEBUG:
        sys.__excepthook__(exctype, value, traceback)
    else:
        print("{}: {}".format(exctype.__name__, value))


sys.excepthook = on_crash


def configure(auth_key, config):
    with open(config['identifier'], "r") as f:
        lines = f.read().splitlines()

    test_api_config = {
        'user': "",
        'password': "",
        'host': "",
        'doi_prefix': "",
        'caller': "test",
    }
    operations_api_config = {
        'user': "",
        'password': "",
        'host': "",
        'doi_prefix': "",
        'caller': "operations",
    }
    managed_prefixes = []
    resolution_domain = ""
    metadb_config = {
        'user': "",
        'password': "",
        'host': "",
        'dbname': "",
    }
    wagtaildb_config = {
        'user': "",
        'password': "",
        'host': "",
        'dbname': "",
    }
    notifications = {
        'error': [],
    }
    for line in lines:
        if line[0] != '#':
            parts = [x.strip() for x in line.split("=")]
            if parts[0] == "test_api_username":
                test_api_config['user'] = parts[1]
            elif parts[0] == "test_api_password":
                test_api_config['password'] = parts[1]
            elif parts[0] == "test_api_host":
                test_api_config['host'] = parts[1]
            elif parts[0] == "test_api_doi_prefix":
                test_api_config['doi_prefix'] = parts[1]
            elif parts[0] == "operations_api_username":
                operations_api_config['user'] = parts[1]
            elif parts[0] == "operations_api_password":
                operations_api_config['password'] = parts[1]
            elif parts[0] == "operations_api_host":
                operations_api_config['host'] = parts[1]
            elif parts[0] == "operations_api_doi_prefix":
                operations_api_config['doi_prefix'] = parts[1]
            elif parts[0] == "managed_prefix":
                managed_prefixes.append(parts[1])
            elif parts[0] == "resolution_domain":
                resolution_domain = parts[1]
            elif parts[0] == "metadata_database_username":
                metadb_config['user'] = parts[1]
            elif parts[0] == "metadata_database_password":
                metadb_config['password'] = parts[1]
            elif parts[0] == "metadata_database_host":
                metadb_config['host'] = parts[1]
            elif parts[0] == "metadata_database_dbname":
                metadb_config['dbname'] = parts[1]
            elif parts[0] == "wagtail_database_username":
                wagtaildb_config['user'] = parts[1]
            elif parts[0] == "wagtail_database_password":
                wagtaildb_config['password'] = parts[1]
            elif parts[0] == "wagtail_database_host":
                wagtaildb_config['host'] = parts[1]
            elif parts[0] == "wagtail_database_dbname":
                wagtaildb_config['dbname'] = parts[1]
            elif parts[0] == "info_notification":
                notifications['info'].append(parts[1])
            elif parts[0] == "error_notification":
                notifications['error'].append(parts[1])

    with open(os.path.join(os.path.dirname(__file__),
                           "local_settings.py"), "w") as f:
        f.write(f"""authorization_key = "{auth_key}"\n""")
        f.write("\ntest_api_config = "
                f"{json.dumps(test_api_config, indent=4)}\n")
        f.write("\noperations_api_config = "
                f"{json.dumps(operations_api_config, indent=4)}\n")
        f.write("\nmanaged_prefixes = "
                f"{json.dumps(managed_prefixes, indent=4)}\n")
        f.write(f"""\nresolution_domain = "{resolution_domain}"\n""")
        f.write("\nmetadb_config = "
                f"{json.dumps(metadb_config, indent=4)}\n")
        f.write("\nwagtaildb_config = "
                f"{json.dumps(wagtaildb_config, indent=4)}\n")
        f.write("\nnotifications = "
                f"{json.dumps(notifications, indent=4)}\n")


def do_url_registration(doi, dsid, api_config, tdir, **kwargs):
    regfile = os.path.join(tdir, dsid + ".reg")
    if 'retire' in kwargs and kwargs['retire']:
        url = f"https://{settings.resolution_domain}/doi/{doi}/"
    else:
        try:
            conn = psycopg2.connect(**settings.metadb_config)
            cursor = conn.cursor()
            cursor.execute(
                    "select r.resolution from dssdb.dsvrsn as v left join "
                    "metautil.doi_registration as r on r.doi ilike v.doi "
                    "where v.dsid = %s", (dsid, ))
            url = cursor.fetchone()
            conn.close()
            if url is not None and url[0] is not None:
                url = url[0]
            else:
                url = (f"https://{settings.resolution_domain}/datasets/"
                       f"/{dsid}/")

        except psycopg2.Error as err:
            raise RuntimeError("metadata database connection error: '{}'"
                               .format(err))

    with open(regfile, "w") as f:
        f.write(f"doi={doi}\n")
        f.write(f"url={url}\n")

    # register the URL
    with open(regfile, "rb") as f:
        try:
            response = requests.put(f"https://{api_config['host']}/doi/{doi}",
                                    auth=(api_config['user'],
                                          api_config['password']),
                                    headers={'Content-type':
                                             "text/plain;charset=UTF-8"},
                                    data=f)
            response.raise_for_status()
        except Exception as err:
            err = ("Error while registering the URL for DOI/dsid: "
                   f"'{doi}/{dsid}': '{err}'")
            sendmail(settings.notifications['error'],
                     "rdadoi@ucar.edu",
                     "DOI Error",
                     err,
                     devel=DEBUG)
            raise RuntimeError(err)

    if response.text != "OK":
        err = ("Unexpected response while registering the URL for DOI/dsid: "
               f"'{doi}/{dsid}': '{response.text}'")
        sendmail(settings.notifications['error'],
                 "rdadoi@ucar.edu",
                 "DOI Error",
                 err,
                 devel=DEBUG)
        raise RuntimeError(err)

    # verify the registration
    num_tries = 0
    while num_tries < 3:
        num_tries += 1
        time.sleep(num_tries * 2)
        try:
            response = requests.get(f"https://{api_config['host']}/doi/{doi}",
                                    auth=(api_config['user'],
                                          api_config['password']))
            response.raise_for_status()
        except Exception as err:
            err = ("Error while retrieving the registered URL for DOI/dsid: "
                   f"'{doi}/{dsid}': '{err}'")
            sendmail(
                settings.notifications['error'],
                "rdadoi@ucar.edu",
                "DOI Error",
                err,
                devel=DEBUG
            )
            raise RuntimeError(err)

        if response.text == url:
            break

        if num_tries == 3:
            err = ("Unexpected response while retrieving the registered URL "
                   f"for DOI/dsid: '{doi}/{dsid}': '{response.text}'")
            sendmail(
                settings.notifications['error'],
                "rdadoi@ucar.edu",
                "DOI Error",
                err,
                devel=DEBUG
            )
            raise RuntimeError(err)


def create_doi(config):
    try:
        conn = psycopg2.connect(**settings.metadb_config)
        cursor = conn.cursor()
    except psycopg2.Error as err:
        raise RuntimeError("metadata database connection error: '{}'"
                           .format(err))

    doi = None
    if config['api_config']['caller'] == "operations":
        cursor.execute(
                "select doi from dssdb.dsvrsn where dsid = %s and status = "
                "'A'", (config['identifier'], ))
        res = cursor.fetchone()
        if res is None:
            raise RuntimeError(
                    "dataset '{}' not found or has not been validated"
                    .format(config['identifier']))
        elif res[0] != "Y":
            raise RuntimeError("dataset '{}' already has an active DOI: '{}'"
                               .format(config['identifier'], res[0]))

        # do a test run using the test API
        test_config = config.copy()
        test_config['api_config'] = settings.test_api_config
        out, warn = create_doi(test_config)
        if len(warn) > 0:
            raise RuntimeError("failed test run: '{}'".format(warn))

        # check for DOIs in the pool and pull one if the pool is not empty
        cursor.execute(
                "select upper(doi) from metautil.doi_pool where "
                "already_pulled is null limit 1")
        doi, = cursor.fetchone() or (None, )
        if doi is not None:
            cursor.execute(
                    "update metautil.doi_pool set already_pulled = 'Y' where "
                    "doi ilike %s", (doi, ))
            conn.commit()

    try:
        cursor.execute("select type from search.datasets where dsid = %s",
                       (config['identifier'], ))
        res = cursor.fetchone()
        conn.close()
    except psycopg2.Error as err:
        raise RuntimeError("metadata database error: '{}'".format(err))
    else:
        if res is None:
            raise RuntimeError("dataset '{}' not found"
                               .format(config['identifier']))

        if res[0] not in ("P", "H"):
            raise RuntimeError(
                    "a DOI can only be assigned to a dataset typed as "
                    "'primary' or 'historical'")

        tdir = make_tempdir("/tmp")
        if len(tdir) == 0:
            raise FileNotFoundError(
                    "unable to create a temporary directory")

        dc, warn = datacite_4.export(
                config['identifier'], settings.metadb_config,
                settings.wagtaildb_config)
        dcfile = os.path.join(tdir, config['identifier'] + ".dc4")
        with open(dcfile, "w") as f:
            f.write(dc)

        if doi is not None:
            with open(dcfile, "rb") as f:
                try:
                    response = requests.put(
                            f"https://{config['api_config']['host']}/metadata/"
                            f"{doi}",
                            auth=(config['api_config']['user'],
                                  config['api_config']['password']),
                            headers={'Content-type':
                                     "application/xml;charset=UTF-8"},
                            data=f)
                    response.raise_for_status()
                except Exception as err:
                    raise RuntimeError("Error sending metadata for pool DOI: "
                                       f"'{doi}': '{err}'")

            out = [f"Success: {doi}"]
        else:
            # mint the DOI and send the associated metadata
            with open(dcfile, "rb") as f:
                try:
                    response = requests.put(
                            f"https://{config['api_config']['host']}/metadata/"
                            f"{config['api_config']['doi_prefix']}",
                            auth=(config['api_config']['user'],
                                  config['api_config']['password']),
                            headers={'Content-type':
                                     "application/xml;charset=UTF-8"},
                            data=f)
                    response.raise_for_status()
                except Exception as err:
                    raise RuntimeError(f"error while minting DOI: '{err}'")

            parts = response.text.split()
            if len(parts) != 2 or parts[0] != "OK":
                raise RuntimeError(
                        "unexpected response while creating DOI: "
                        f"'{response.text}'")

            doi = parts[-1][1:-1]
            out = [f"Success: {doi}"]

        # register the dereferencing URL for the DOI
        time.sleep(5)
        do_url_registration(doi, config['identifier'], config['api_config'],
                            tdir)
        if config['api_config']['caller'] == "operations":
            out.append("View the DOI at https://commons.datacite.org/?query="
                       + doi)

    finally:
        if 'tdir' in locals():
            remove_tempdir(tdir)

    return ("\n".join(out), warn)


def update_doi(config, **kwargs):
    parts = config['identifier'].split("==")
    if len(parts) != 2:
        raise RuntimeError("invalid relation '{}'"
                           .format(config['identifier']))

    doi = parts[0]
    dsid = parts[1]
    tdir = make_tempdir("/tmp")
    if len(tdir) == 0:
        raise FileNotFoundError("unable to create a temporary directory")

    try:
        retire = True if 'retire' in kwargs and kwargs['retire'] else False
        dc, warn = datacite_4.export(
                dsid, settings.metadb_config, settings.wagtaildb_config,
                mandatoryOnly=retire)
        # validate the DataCite XML before sending it
        root = ElementTree.fromstring(dc).find(".")
        schema_parts = root.get(
                "{http://www.w3.org/2001/XMLSchema-instance}"
                "schemaLocation").split()
        xml_schema = ElementTree.XMLSchema(ElementTree.parse(schema_parts[-1]))
        xml_schema.assertValid(root)
        dcfile = os.path.join(tdir, dsid + ".dc4")
        with open(dcfile, "w") as f:
            f.write(dc)

        # send the XML to DataCite
        with open(dcfile, "rb") as f:
            try:
                response = requests.put(
                        f"https://{config['api_config']['host']}/metadata/"
                        f"{doi}",
                        auth=(config['api_config']['user'],
                              config['api_config']['password']),
                        headers={'Content-type':
                                 "application/xml;charset=UTF-8"},
                        data=f)
                response.raise_for_status()
            except Exception as err:
                err = f"Error sending metadata for DOI: '{doi}': '{err}'"
                sendmail(
                    settings.notifications['error'],
                    "rdadoi@ucar.edu",
                    "DataCite transfer error",
                    err,
                    devel=DEBUG
                )
                raise RuntimeError(err)

        if response.text.find("OK") != 0:
            err = ("Unexpected response while sending metadata for DOI: "
                   "'{}': '{}'").format(doi, response.text)
            sendmail(
                settings.notifications['error'],
                "rdadoi@ucar.edu",
                "DataCite transfer - bad response",
                err,
                devel=DEBUG
            )
            raise RuntimeError(err)

        do_url_registration(doi, dsid, config['api_config'], tdir,
                            retire=retire)

    finally:
        remove_tempdir(tdir)

    return warn


def main():
    if len(sys.argv[1:]) < 3:
        print(
            "usage: {} <authorization_key> [options...] <mode> <identifier>"
            .format(sys.argv[0][sys.argv[0].rfind("/")+1:]) + "\n"
            "\nmode (must be one of the following):\n"
            "    configure <file>    initialize/update configuration from "
            "entries in <file>\n"
            "                        file 'local_settings.py' is created\n"
            "    create <dnnnnnn>    mint and register a new DOI for dataset "
            "dnnnnnn\n"
            "    update <relation>   update the <DOI==dsid> relationship for "
            "an existing DOI\n"
            "    terminate <DOI>     terminate the DOI and update the URL "
            "registration to\n"
            "                        point to a 'dead' landing page\n"
            "\noptions:\n"
            "    --debug  show stack trace for an exception\n"
            "    -t       run in test mode\n"
        )
        sys.exit(1)

    args = sys.argv[1:]
    auth_key = args[0]
    if len(auth_key) == 0:
        raise ValueError("authorization key cannot be empty")

    del args[0]
    identifier = args[-1]
    del args[-1]
    config = {'identifier': identifier}
    mode = args[-1]
    del args[-1]
    global DEBUG
    DEBUG = True if "--debug" in args else False

    if mode == "configure":
        configure(auth_key, config)
    else:
        try:
            if "-t" in args:
                config.update({'api_config': settings.test_api_config})
            else:
                config.update({'api_config': settings.operations_api_config})

        except Exception:
            raise RuntimeError("did you forget to configure the tool?")

        if auth_key != settings.authorization_key:
            raise ValueError("bad authorization key")

        if mode == "create":
            out, warn = create_doi(config)
        elif mode == "update":
            warn = update_doi(config, retire=False)
        elif mode == "terminate":
            warn = update_doi(config, retire=True)
        else:
            raise ValueError("invalid mode")
            sys.exit(1)

        if len(warn) > 0:
            print("Warning(s):\n{}".format(warn), file=sys.stderr)

        if 'out' in locals() and len(out) > 0:
            print(out)

    sys.exit(0)


if __name__ == "__main__":
    main()
