#!/usr/bin/env python3
"""
JHU cholera database -> AI workflow format converter.

Writes data/{ISO}/cholera_data_jhu.csv and data/{ISO}/metadata_jhu.csv for the
40 MOSAIC countries (pilot countries only when named with --iso) from the JHU
cholera database checkout (../jhu_cholera_data/data, or $JHU_DATA_PATH).

Row checks
----------
- A row whose Location names another country (e.g. an AFR::ZWE row filed in
  South Africa's collections) is skipped.
- A row whose Location names the right country under a region prefix scope
  does not accept for it is kept; the run prints how many, because the weekly
  builder reads only accepted prefixes. (Somalia's JHU rows are EMR::SOM, which
  scope accepts for Somalia.)
- A row with deaths > sCh or cCh > sCh is kept as JHU reported it and flagged.

Every skipped or flagged row is listed in data/{ISO}/jhu_skipped_rows.csv
(column `action`: skipped or kept). Pilot countries also drop age/sex strata
and rows with no location, date or count, and always get the file; for other
countries it is written only when something is listed, and a stale one is
removed.

Writing
-------
All files of a country are written to temporary files and moved into place
with os.replace once the whole country has converted; a country whose JHU
files cannot all be read is not written at all. Every target is checked for
write permission before anything is converted: the baselines are normally
locked read-only by py/protect_baselines.py, and a locked target stops the
run with a request to run `python3 py/protect_baselines.py unlock` first.

Usage:
    python3 py/convert_jhu_to_workflow.py                  # the 40 MOSAIC countries
    python3 py/convert_jhu_to_workflow.py --iso ZAF,SOM
    python3 py/convert_jhu_to_workflow.py --iso NPL --out-dir /tmp/jhu_check

Exit status: 0 every country converted; 1 a country failed or a target is
read-only; 2 usage error (unknown flag, unknown country code).
"""

import pandas as pd
import os
import stat
import sys
import csv
import tempfile
from pathlib import Path
import logging

sys.path.insert(0, str(Path(__file__).resolve().parent))
import scope  # noqa: E402

# Setup logging
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parent.parent
# JHU_DATA_PATH overrides the location of the JHU checkout.
JHU_DATA_PATH = os.environ.get('JHU_DATA_PATH',
                               str(ROOT.parent / 'jhu_cholera_data' / 'data'))
OUTPUT_DATA_PATH = str(ROOT / "data")
UNLOCK_HINT = ("Run `python3 py/protect_baselines.py unlock` first, then "
               "`python3 py/protect_baselines.py lock` after the conversion to "
               "make the baselines read-only again and record their new checksums.")

# Country ISO code mapping for MOSAIC framework countries only
COUNTRY_ISO_MAPPING = {
    'Angola': 'AGO',
    'Benin': 'BEN', 
    'Botswana': 'BWA',
    'Burkina Faso': 'BFA',
    'Burundi': 'BDI',
    'Cameroon': 'CMR',
    'Central African Republic': 'CAF',
    'Chad': 'TCD',
    'Cote d\'Ivoire': 'CIV',  
    'Democratic Republic of the Congo': 'COD',
    'Republic of the Congo': 'COG',
    'Equatorial Guinea': 'GNQ',
    'Eritrea': 'ERI',
    'Ethiopia': 'ETH',
    'Gabon': 'GAB',
    'Gambia': 'GMB',
    'Ghana': 'GHA',
    'Guinea': 'GIN',
    'Guinea-Bissau': 'GNB',
    'Kenya': 'KEN',
    'Liberia': 'LBR',
    'Malawi': 'MWI',
    'Mali': 'MLI',
    'Mauritania': 'MRT',
    'Mozambique': 'MOZ',
    'Namibia': 'NAM',
    'Niger': 'NER',
    'Nigeria': 'NGA',
    'Rwanda': 'RWA',
    'Senegal': 'SEN',
    'Sierra Leone': 'SLE',
    'Somalia': 'SOM',
    'South Africa': 'ZAF',
    'South Sudan': 'SSD',
    'Swaziland': 'SWZ',  # JHU uses 'Swaziland'; official name is now Eswatini
    'Tanzania': 'TZA',
    'Togo': 'TGO',
    'Uganda': 'UGA',
    'Zambia': 'ZMB',
    'Zimbabwe': 'ZWE'
}

def get_jhu_confidence_weight(primary_flag, phantom_flag, source_tags):
    """
    Assign confidence weights based on JHU data quality indicators.
    
    JHU data is generally high quality (Level 1-2), but we differentiate based on:
    - Primary vs non-primary data
    - Phantom flag indicating potential data quality issues
    - Source tags (WHOannual, WHOafro, UNICEFcp, etc.)
    """
    
    # Start with high baseline for JHU data
    base_weight = 0.95
    
    # Adjust based on flags
    if phantom_flag:
        base_weight *= 0.7  # Phantom data has quality concerns
    
    if not primary_flag:
        base_weight *= 0.9  # Non-primary slightly lower confidence
    
    # Adjust based on source tags
    if source_tags:
        if 'WHOannual' in source_tags:
            base_weight = min(base_weight * 1.05, 1.0)  # WHO annual is highest quality
        elif 'WHOafro' in source_tags:
            base_weight = min(base_weight * 1.02, 1.0)  # WHO AFRO also high quality
        elif 'UNICEFcp' in source_tags:
            base_weight *= 0.95  # UNICEF good but slightly lower than WHO
    
    return round(min(base_weight, 1.0), 2)

def safe_get_value(obs_row, col_name, default=None):
    """Safely extract a value from observation row, handling missing columns and empty values."""
    if col_name not in obs_row.index:
        return default
    
    val = obs_row[col_name]
    if pd.isna(val) or val == '' or val == '""' or val == "''":
        return default
    return val

def safe_numeric_convert(value):
    """Safely convert value to numeric, handling various string representations."""
    if value is None:
        return None
    
    try:
        # Handle string representations
        if isinstance(value, str):
            value = value.strip().replace('"', '').replace("'", '')
            if value == '' or value.lower() in ['nan', 'na', 'null', 'none']:
                return None
        
        # Convert to float first, then int if it's a whole number
        num_val = float(value)
        if num_val.is_integer():
            return int(num_val)
        return num_val
        
    except (ValueError, TypeError, AttributeError):
        return None

def convert_jhu_observation_to_workflow(obs_row, metadata_df, country_iso, source_index_start,
                                        pilot=False):
    """
    Convert a single JHU observation row to AI workflow format.
    
    Handles variable JHU formats robustly.
    """
    
    # Get core values with robust handling
    location = safe_get_value(obs_row, 'Location', '')
    tl = safe_get_value(obs_row, 'TL', '')
    tr = safe_get_value(obs_row, 'TR', '')
    primary = safe_get_value(obs_row, 'Primary', True)
    phantom = safe_get_value(obs_row, 'Phantom', False)
    
    # Handle deaths and cases with robust numeric conversion
    deaths = safe_numeric_convert(safe_get_value(obs_row, 'deaths'))
    sch = safe_numeric_convert(safe_get_value(obs_row, 'sCh'))
    
    # Try to get confirmed cases if available (some JHU files have extended columns)
    cch = None
    for col in ['cCh', 'cCh_RDT', 'cCh_PCR']:
        if col in obs_row.index:
            cch = safe_numeric_convert(safe_get_value(obs_row, col))
            if cch is not None:
                break
    
    # Calculate CFR if possible
    cfr = None
    if deaths is not None and sch is not None and sch > 0:
        cfr = round((deaths / sch) * 100, 1)
    
    # Use TR as reporting date for JHU data (end of observation period)
    reporting_date = tr
    
    # Generate processing notes
    processing_notes = f"Converted from JHU database. Primary: {primary}, Phantom: {phantom}"
    if deaths is not None and sch is not None:
        processing_notes += f" - JHU reported {sch} cases, {deaths} deaths"
    elif sch is not None:
        processing_notes += f" - JHU reported {sch} cases"
    elif deaths is not None:
        processing_notes += f" - JHU reported {deaths} deaths"
    
    if pilot and sch is None and cch is not None:
        processing_notes += f" - JHU reported {cch} confirmed cases (cCh only)"

    # Phantom rows are JHU's own aggregates (e.g. Nepal 2021: the national
    # total of the municipal rows), not validated absences. A phantom zero was
    # previously noted "Zero transmission period validated by JHU", which it is
    # not. Note text only; the weekly builder reads no evidence from it.
    if phantom and (sch is None or sch == 0):
        processing_notes += " - Phantom row; zero not verified"
    
    # Skip rows with no meaningful data. Pilot countries keep rows that carry
    # only a confirmed count (Nepal EDCD/EWARS report lab-confirmed cases).
    if location == '' or tl == '' or tr == '' or \
            (deaths is None and sch is None and not (pilot and cch is not None)):
        return None
    
    return {
        'Location': location,  # Already in AFR::ISO format
        'TL': tl,
        'TR': tr, 
        'deaths': deaths if deaths is not None else '',
        'sCh': sch if sch is not None else '',
        'cCh': cch if cch is not None else '',
        'CFR': cfr if cfr is not None else '',
        'reporting_date': reporting_date,
        'source_index': source_index_start,  # Will be updated with actual metadata index
        'source': 'JHU Cholera Database',  # Will be updated with specific source
        'confidence_weight': get_jhu_confidence_weight(primary, phantom, ''),
        'processing_notes': processing_notes,
        'source_database': 'JHU'
    }

def convert_jhu_metadata_to_workflow(jhu_metadata_df, country_name):
    """
    Convert JHU metadata to AI workflow metadata format.
    """
    
    workflow_metadata = []
    
    for idx, row in jhu_metadata_df.iterrows():
        # Extract source information from UID and Tags
        uid = row['UID']
        tags = row['Tags'] if pd.notna(row['Tags']) else ''
        
        # Determine source name based on tags
        if 'WHOannual' in tags:
            source_name = f"WHO Annual Cholera Report (UID: {uid})"
        elif 'WHOafro' in tags:
            source_name = f"WHO AFRO Surveillance Report (UID: {uid})"
        elif 'UNICEFcp' in tags:
            source_name = f"UNICEF Country Programme Report (UID: {uid})"
        else:
            source_name = f"JHU Cholera Database (UID: {uid})"
        
        # Date range - split into TL and TR columns
        tl = row['Earliest observation']
        tr = row['Latest observation']
        
        # Description
        description = f"JHU cholera database entry with {row['# of observations']} observations. Frequency: {row['Observation Frequency']}. Updated: {row['Updated On']}"
        if tags:
            description += f" Source tags: {tags}"
        
        # Reliability level based on source tags (as integer)
        if 'WHOannual' in tags or 'WHOafro' in tags:
            reliability_level = 1
        elif 'UNICEFcp' in tags:
            reliability_level = 2
        else:
            reliability_level = 2  # JHU data is generally high quality
        
        workflow_metadata.append({
            'Index': idx + 1,  # Sequential indexing starting from 1
            'Source': source_name,
            'URL': f"https://github.com/InstituteforDiseaseModeling/jhu_cholera_data/blob/main/data/{country_name}/ObservationCollection{uid}.csv",
            'Description': description,
            'TL': tl,
            'TR': tr,
            'Reliability_Level': reliability_level,
            'source_database': 'JHU'
        })
    
    return workflow_metadata

STRATA_COLS = ("age_L", "age_R", "sex")
SKIP_LOG_COLS = ["collection_uid", "row", "Location", "TL", "TR", "sCh", "cCh", "deaths",
                 "Primary", "Phantom", "age_L", "age_R", "sex", "action", "reason"]
SKIP_LOG = "jhu_skipped_rows.csv"
OUTPUT_FILES = ("cholera_data_jhu.csv", "metadata_jhu.csv", SKIP_LOG)


def location_iso(loc):
    """The ISO component of a Location code ('AFR::ZWE::Harare' -> 'ZWE')."""
    parts = (loc or "").strip().split("::")
    return parts[1] if len(parts) >= 2 else None


def _atomic_writes(writers):
    """writers: [(target Path, fn(tmp_path))]. Replace targets only after all
    temporary files are complete; on any failure no target is touched."""
    umask = os.umask(0)
    os.umask(umask)
    temps = []
    try:
        for target, write in writers:
            mode = (stat.S_IMODE(target.stat().st_mode) if target.exists()
                    else 0o666 & ~umask)
            fd, tmp = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp",
                                       dir=target.parent)
            os.close(fd)
            temps.append((tmp, target))
            write(tmp)
            os.chmod(tmp, mode)
        for tmp, target in temps:
            os.replace(tmp, target)
    finally:
        for tmp, _ in temps:
            if os.path.exists(tmp):
                os.unlink(tmp)


def read_only_targets(out_root, isos):
    """Existing output files (or directories) the run could not replace."""
    blocked = []
    for iso in isos:
        d = Path(out_root) / iso
        blocked += [d / n for n in OUTPUT_FILES
                    if (d / n).exists() and not os.access(d / n, os.W_OK)]
        if d.exists() and not os.access(d, os.W_OK):
            blocked.append(d)
    return blocked


def process_country(country_name, country_iso, out_root=None):
    """Convert one country's JHU collections; True when its files were written.

    Pilot countries (reference/pipeline_countries.json) differ in three ways:
    rows stratified by age or sex are dropped (the unstratified totals are
    kept), rows with only a confirmed count are kept, and every row dropped
    for those reasons is logged. For every country, rows whose Location names
    another country are dropped and logged, and rows with deaths > sCh or
    cCh > sCh are kept and logged (data/{ISO}/jhu_skipped_rows.csv).
    """
    pilot = scope.is_pilot(country_iso)
    logged = []
    prefix_rows = 0
    errors = []

    logger.info(f"Processing {country_name} ({country_iso}){' [pilot]' if pilot else ''}")

    jhu_country_path = f"{JHU_DATA_PATH}/{country_name}"
    output_country_path = Path(out_root or OUTPUT_DATA_PATH) / country_iso

    if not os.path.exists(jhu_country_path):
        logger.error(f"JHU data not found for {country_name}: {jhu_country_path}")
        return False

    try:
        jhu_metadata_path = f"{jhu_country_path}/metadata.csv"
        if not os.path.exists(jhu_metadata_path):
            logger.error(f"No metadata found for {country_name}")
            return False

        jhu_metadata_df = pd.read_csv(jhu_metadata_path)
        logger.info(f"Found {len(jhu_metadata_df)} metadata entries for {country_name}")

        workflow_metadata = convert_jhu_metadata_to_workflow(jhu_metadata_df, country_name)

        workflow_data = []
        # os.listdir order, as the existing baselines were built with. It is
        # filesystem-dependent; sorting would renumber every JHU Index (which
        # AI-layer notes cite) at the next regeneration, so it is left as is.
        observation_files = [f for f in os.listdir(jhu_country_path)
                             if f.startswith('ObservationCollection') and f.endswith('.csv')]

        for obs_file in observation_files:
            uid = obs_file.replace('ObservationCollection', '').replace('.csv', '')

            try:
                metadata_entry = jhu_metadata_df[jhu_metadata_df['UID'] == int(uid)]
                if metadata_entry.empty:
                    errors.append(f"{obs_file}: no metadata entry for UID {uid}")
                    continue

                metadata_index = metadata_entry.index[0] + 1  # 1-based indexing

                try:
                    obs_df = pd.read_csv(f"{jhu_country_path}/{obs_file}")
                except Exception as e:
                    errors.append(f"{obs_file}: could not be read: {e}")
                    continue

                for row_no, (_, obs_row) in enumerate(obs_df.iterrows(), start=1):
                    def _log(action, reason):
                        logged.append({"collection_uid": uid, "row": row_no,
                                       "action": action, "reason": reason,
                                       **{c: safe_get_value(obs_row, c, "") for c in SKIP_LOG_COLS
                                          if c not in ("collection_uid", "row", "action", "reason")}})
                    if pilot and any(safe_get_value(obs_row, c) is not None for c in STRATA_COLS):
                        _log("skipped", "age/sex stratum (pilot: unstratified totals kept)")
                        continue
                    workflow_obs = convert_jhu_observation_to_workflow(obs_row, jhu_metadata_df, country_iso,
                                                                       metadata_index, pilot=pilot)

                    if workflow_obs is None:  # Skip rows with no meaningful data
                        if pilot:
                            _log("skipped", "no location/date or no case/death count")
                        continue

                    loc = str(workflow_obs['Location']).strip()
                    if not scope.location_belongs(loc, country_iso):
                        if location_iso(loc) == country_iso:
                            prefix_rows += 1  # right country, region prefix scope does not accept
                        else:
                            _log("skipped", f"Location {loc} names another country, "
                                            f"not {country_iso}")
                            continue

                    sch, deaths, cch = workflow_obs['sCh'], workflow_obs['deaths'], workflow_obs['cCh']
                    if sch != '' and deaths != '' and deaths > sch:
                        _log("kept", f"deaths {deaths} > sCh {sch}: kept as JHU reported it")
                    if sch != '' and cch != '' and cch > sch:
                        _log("kept", f"cCh {cch} > sCh {sch}: kept as JHU reported it")

                    # Update source information from metadata
                    workflow_obs['source_index'] = metadata_index
                    workflow_obs['source'] = workflow_metadata[metadata_index - 1]['Source']

                    # Update confidence weight based on metadata tags
                    tags = metadata_entry.iloc[0]['Tags'] if pd.notna(metadata_entry.iloc[0]['Tags']) else ''
                    workflow_obs['confidence_weight'] = get_jhu_confidence_weight(
                        workflow_obs['Location'] != '' and workflow_obs['TL'] != '',  # Use data completeness as primary indicator
                        safe_get_value(obs_row, 'Phantom', False),
                        tags
                    )

                    workflow_data.append(workflow_obs)

            except Exception as e:
                errors.append(f"{obs_file}: {e}")
                continue

        if errors:
            # A baseline silently missing a collection is worse than a stale one.
            logger.error(f"{country_iso}: not written; {len(errors)} JHU file(s) failed: "
                         + "; ".join(errors[:5]))
            return False

        if not workflow_data:
            logger.error(f"No valid data converted for {country_name}")
            return False

        workflow_data_df = pd.DataFrame(workflow_data)
        workflow_metadata_df = pd.DataFrame(workflow_metadata)
        workflow_data_df.insert(0, 'Index', range(1, len(workflow_data_df) + 1))

        output_country_path.mkdir(parents=True, exist_ok=True)
        data_file_path = output_country_path / "cholera_data_jhu.csv"
        metadata_file_path = output_country_path / "metadata_jhu.csv"
        log_path = output_country_path / SKIP_LOG

        def _write_log(tmp):
            with open(tmp, "w", newline="", encoding="utf-8") as fh:
                w = csv.DictWriter(fh, fieldnames=SKIP_LOG_COLS, lineterminator="\n")
                w.writeheader()
                w.writerows(logged)

        writers = [(data_file_path, lambda tmp: workflow_data_df.to_csv(tmp, index=False)),
                   (metadata_file_path, lambda tmp: workflow_metadata_df.to_csv(tmp, index=False))]
        if pilot or logged:
            writers.append((log_path, _write_log))
        _atomic_writes(writers)
        if not (pilot or logged) and log_path.exists():
            log_path.unlink()
            logger.info(f"{country_iso}: removed stale {log_path} (nothing to list)")

        n_skip = sum(1 for e in logged if e["action"] == "skipped")
        n_kept = len(logged) - n_skip
        if logged:
            logger.info(f"{country_iso}: {n_skip} JHU rows skipped, {n_kept} kept but flagged -> "
                        f"{log_path}")
        if prefix_rows:
            logger.warning(f"{country_iso}: {prefix_rows} rows use a region prefix that scope does "
                           f"not accept for {country_iso} (accepted: "
                           f"{scope.accept_prefixes(country_iso)}); kept. The weekly builder "
                           f"reads only accepted prefixes.")
        logger.info(f"Converted {country_name}: {len(workflow_data_df)} observations, "
                    f"{len(workflow_metadata_df)} sources")
        return True

    except Exception as e:
        logger.error(f"Error processing {country_name}: {str(e)}")
        return False


def parse_args(argv=None):
    import argparse
    ap = argparse.ArgumentParser(
        prog="convert_jhu_to_workflow.py",
        description="Convert the JHU cholera database into data/{ISO}/cholera_data_jhu.csv and "
                    "data/{ISO}/metadata_jhu.csv. Rows naming another country are skipped; "
                    "skipped and flagged rows are listed in data/{ISO}/jhu_skipped_rows.csv.",
        epilog="Exit status: 0 every country converted, 1 a country failed or a target is "
               "read-only, 2 usage error. The JHU checkout is read from $JHU_DATA_PATH or "
               "../jhu_cholera_data/data.")
    ap.add_argument("--iso", metavar="ISO[,ISO...]",
                    help="comma-separated ISO3 codes (default: the 40 MOSAIC countries; a pilot "
                         "such as NPL is converted only when named here)")
    ap.add_argument("--out-dir", metavar="DIR",
                    help="write {DIR}/{ISO}/ instead of data/{ISO}/")
    args = ap.parse_args(argv)
    args.wanted = None
    if args.iso is not None:
        codes = [c for c in args.iso.split(",") if c.strip()]
        if not codes:
            ap.error("--iso needs at least one ISO code")
        try:
            args.wanted = scope.resolve_isos(codes)
        except ValueError as e:
            ap.error(str(e))
    return args


def main(argv=None):
    """Convert the selected countries; returns the process exit status."""
    args = parse_args(argv)
    out_root = args.out_dir or OUTPUT_DATA_PATH
    mapping = dict(COUNTRY_ISO_MAPPING)
    if args.wanted is not None:
        for iso in args.wanted:
            if scope.is_pilot(iso):
                mapping[scope.settings(iso).get("jhu_name") or scope.country_name(iso)] = iso
        mapping = {k: v for k, v in mapping.items() if v in args.wanted}

    logger.info(f"JHU data path: {JHU_DATA_PATH}")
    logger.info(f"Output path: {out_root}")

    blocked = read_only_targets(out_root, mapping.values())
    if blocked:
        logger.error("Nothing converted: these targets are read-only (the baseline lock):\n  "
                     + "\n  ".join(str(p) for p in blocked) + "\n" + UNLOCK_HINT)
        return 1

    os.makedirs(out_root, exist_ok=True)

    successful_countries = []
    failed_countries = []
    for country_name, country_iso in mapping.items():
        if process_country(country_name, country_iso, out_root):
            successful_countries.append(country_iso)
        else:
            failed_countries.append(country_iso)

    logger.info(f"JHU conversion: {len(successful_countries)}/{len(mapping)} countries converted")
    if failed_countries:
        logger.error(f"Failed (files left as they were): {', '.join(failed_countries)}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
