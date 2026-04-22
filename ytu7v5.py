##
import configparser
import datetime
import filecmp
import json
import logging
import os
import requests
import shutil
import subprocess
import sys
import time
import traceback

####
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
import html
import string
import requests

# ==============================================================================
# Refactored YouTube4TVH Script with Logging
# This script automates the process of updating a YouTube M3U playlist,
# refreshing the associated Tvheadend network, and handling DVR timers.
#
# Changes in this version:
# - All output is now handled by the Python logging module.
# - Log messages are formatted with timestamps and log levels.
# - The 'end_check_time_seconds' variable is now read from the config.ini file.
# - Log output is now directed to a file named 'youtube_refresh.log'.
# - The YouTube API constants are now read from config.ini
# ==============================================================================


# Sample ini file 2025-08-13
"""
[Kodi]
libreelec_ip = 192.168.2.26
kodi_jsonrpc_port = 8080

[Tvheadend]
tvheadend_ip = 192.168.2.30
tvheadend_http_port = 9981

[Paths]
# All file system paths used by the script
youtube4tvh_main_script = /home/pi/youtube4tvh/youtube4tvh/main.py
m3u_base_path = /home/pi/tvheadend/m3u
ytsearch_dir = /home/pi/python/ytsearch
ytsearch_venv_python = /home/pi/python/ytsearch/.venv/bin/python
ytsearch_script = /home/pi/python/ytsearch/ytsearch6.py

[API_Keys]
# API keys for external services
youtube_api_key = 
whatsapp_api_key = 
whatsapp_phone_number = 

[Timing]
# The time of day (in seconds from midnight) to stop checking for updates.
end_check_time_seconds = 72870

[YouTube]
api_service_name = youtube
api_version = v3
"""


# --- Configuration Class ---
# This class centralizes all script configuration. It now reads the
# configuration from a `config.ini` file.
class Config:
    def __init__(self, config_file="config.ini"):
        self.config = configparser.ConfigParser()
        if not self.config.read(config_file):
            logging.warning(
                "Configuration file '%s' not found or is empty.", config_file
            )
            # Fallbacks are used below, but this is a good place to warn.

        # LibreElec (Kodi) settings
        self.libreelec_ip = self.config.get(
            "Kodi", "libreelec_ip", fallback="192.168.2.26"
        )
        self.kodi_jsonrpc_port = self.config.get(
            "Kodi", "kodi_jsonrpc_port", fallback="8080"
        )

        # Tvheadend settings
        self.tvheadend_ip = self.config.get(
            "Tvheadend", "tvheadend_ip", fallback="192.168.2.30"
        )
        self.tvheadend_http_port = self.config.get(
            "Tvheadend", "tvheadend_http_port", fallback="9981"
        )
        self.tvheadend_auth = requests.auth.HTTPDigestAuth(
            "", ""
        )  # Assuming no username/password

        # Script paths
        self.youtube4tvh_main_script = self.config.get(
            "Paths",
            "youtube4tvh_main_script",
            fallback="/home/pi/youtube4tvh/youtube4tvh/main.py",
        )
        self.m3u_base_path = self.config.get(
            "Paths", "m3u_base_path", fallback="/home/pi/tvheadend/m3u"
        )
        self.ytsearch_dir = self.config.get(
            "Paths", "ytsearch_dir", fallback="/home/pi/python/ytsearch"
        )
        self.ytsearch_venv_python = self.config.get(
            "Paths",
            "ytsearch_venv_python",
            fallback=os.path.join(self.ytsearch_dir, ".venv", "bin", "python"),
        )
        self.ytsearch_script = self.config.get(
            "Paths",
            "ytsearch_script",
            fallback=os.path.join(self.ytsearch_dir, "ytsearch6.py"),
        )

        # API Keys
        self.youtube_api_key = self.config.get(
            "API_Keys", "youtube_api_key", fallback=os.getenv("YOUTUBE_API_KEY")
        )
        self.whatsapp_api_key = self.config.get(
            "API_Keys", "whatsapp_api_key", fallback=os.getenv("WHATSAPP_API_KEY")
        )
        self.whatsapp_phone_number = self.config.get(
            "API_Keys", "whatsapp_phone_number", fallback="447710770918"
        )

        # Timing settings
        self.end_check_time_seconds = self.config.getint(
            "Timing", "end_check_time_seconds", fallback=(20 * 3600 + 14 * 60 + 30)
        )

        # YouTube API settings
        self.youtube_api_service_name = self.config.get(
            "YouTube", "api_service_name", fallback="youtube"
        )
        self.youtube_api_version = self.config.get(
            "YouTube", "api_version", fallback="v3"
        )



# --- Client Classes for External Services ---
class KodiClient:
    def __init__(self, ip, port):
        self.base_url = f"http://kodi:kodi@{ip}:{port}/jsonrpc"

    def show_notification(self, title, message):
        """Sends a notification to Kodi via JSON-RPC."""
        headers = {"Accept": "application/json", "Content-type": "application/json"}
        payload = {
            "id": 1,
            "jsonrpc": "2.0",
            "method": "GUI.ShowNotification",
            "params": {"title": title, "message": message},
        }
        try:
            response = requests.post(
                self.base_url, headers=headers, json=payload, timeout=10
            )
            response.raise_for_status()
        except requests.exceptions.RequestException as e:
            logging.error("Error sending Kodi notification: %s", e)


class TvheadendClient:
    def __init__(self, ip, port, auth):
        self.base_url = f"http://{ip}:{port}/api"
        self.auth = auth

    def _make_api_call(self, endpoint, data=None):
        """Helper for making authenticated POST requests."""

        # 2025-08-06 'headers' is critical for filter operation
        headers = {"Content-Type": "application/x-www-form-urlencoded"}

        url = f"{self.base_url}/{endpoint}"
        try:
            response = requests.post(
                url, auth=self.auth, data=data, headers=headers, timeout=10
            )
            response.raise_for_status()
            return response.json()
        except requests.exceptions.RequestException as e:
            logging.error("Error making API call to %s: %s", endpoint, e)
        except json.JSONDecodeError as e:
            logging.error("Error decoding JSON from %s: %s", endpoint, e)
        return None

    def get_uuid(self, api_path, filter_field, filter_value):
        """Fetches a UUID based on a filter."""

        ####  'filter=[{"type":"string", "value":"'"$profileName"'", "field":"name"}]  ####
        data = [{"type": "string", "value": filter_value, "field": filter_field}]
        data = "filter=" + json.dumps(data)

        result = self._make_api_call(api_path, data=data)

        logging.info("def get_uuid(): %s, %s = %s", filter_value, filter_field, data)

        if result and "entries" in result and len(result["entries"]) > 0:
            return result["entries"][0].get("uuid")
        return None

    def delete_mux(self, mux_uuid):
        """Deletes a mux by its UUID."""
        logging.info("def delete_mux(): %s", mux_uuid)
        self._make_api_call("idnode/delete", data={"uuid": mux_uuid})

    def scan_network(self, net_uuid):
        """Triggers a network scan."""
        logging.info("def scan_network(): %s", net_uuid)
        self._make_api_call("mpegts/network/scan", data={"uuid": net_uuid})

    def get_mux_scan_status(self, net_uuid):
        """Gets the scan status and channel/service counts for a network's mux."""
        api_path = "mpegts/mux/grid"

        #### 'filter=[{"type":"string", "value":"'"$netuuid"'", "field":"network_uuid"}]'  ####
        data = [{"type": "string", "value": net_uuid, "field": "network_uuid"}]
        data = "filter=" + json.dumps(data)

        logging.info("def get_mux_scan_status(): %s = %s", net_uuid, data)

        result = self._make_api_call(api_path, data=data)

        if result and "entries" in result and len(result["entries"]) > 0:
            mux_entry = result["entries"][0]
            return {
                "scan_state": mux_entry.get("scan_state", -1),
                "num_chn": mux_entry.get("num_chn", 0),
                "num_svc": mux_entry.get("num_svc", 0),
            }
        return None

    def set_dvr_timer(self, channel_name, start_time_dt):
        """Sets a DVR timer for a specific channel."""
        profile_name = "localrec"

        config_uuid = self.get_uuid("dvr/config/grid", "name", profile_name)

        logging.info("def set_dvr_timer(): %s, UUID: %s", profile_name, config_uuid)
        logging.info("Channel: %s", channel_name)

        if not config_uuid:
            logging.error("Error: DVR profile '%s' not found.", profile_name)
            return False

        # End time is hardcoded to today 21:30:00
        end_time_dt = start_time_dt.replace(hour=21, minute=30, second=0, microsecond=0)
        start_timestamp = int(start_time_dt.timestamp())
        end_timestamp = int(end_time_dt.timestamp())

        start_time_eng = start_time_dt.strftime("%d-%m-%Y")
        start_time_eng1 = start_time_dt.strftime("%d-%m-%Y %H:%M:%S %c")

        logging.info("Setting timer for %s", start_time_eng1)

        timer_payload = {
            "conf": json.dumps(
                {
                    "config_name": config_uuid,
                    "start": str(start_timestamp),
                    "stop": str(end_timestamp),
                    "channelname": channel_name,
                    "title": {"eng": f"{channel_name} {start_time_eng}"},
                    "subtitle": {"eng": f"{channel_name} {start_time_eng1}"},
                }
            )
        }
        result = self._make_api_call("dvr/entry/create", data=timer_payload)
        return result is not None


class WhatsappClient:
    def __init__(self, api_key, phone_number):
        self.api_key = api_key
        self.phone_number = phone_number
        self.base_url = "https://api.callmebot.com/whatsapp.php"

    def send_notification(self, message):
        """Sends a message via the CallMeBot WhatsApp API."""
        params = {"phone": self.phone_number, "text": message, "apikey": self.api_key}
        try:
            requests.get(self.base_url, params=params, timeout=10)
        except requests.exceptions.RequestException as e:
            logging.error("Error sending WhatsApp notification: %s", e)


# --- Main Script Logic ---
def run_youtube4tvh_script(config, m3u_full_path, slfile):
    """Executes the youtube4tvh script and updates the m3u file."""
    logging.info("Running youtube4tvh main script...")
    try:
        result = subprocess.run(
            [
                sys.executable,
                config.youtube4tvh_main_script,
                f"--apikey={config.youtube_api_key}",
                f"--pipecmd=pipe:///config/streamlink/{slfile}",
                "--mode",
                "update",
                f"--m3uinput={m3u_full_path}",
                f"--m3uoutput={m3u_full_path}",
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        logging.info("youtube4tvh stdout:\n%s", result.stdout)
        if result.stderr:
            logging.warning("youtube4tvh stderr:\n%s", result.stderr)
        return True
    except (FileNotFoundError, subprocess.CalledProcessError) as e:
        logging.error("Error running youtube4tvh script: %s", e)
        return False


def scan_query(config, kodi_client, tvh_client, m3ufile, slfile):
    """
    Updates the M3U file, compares it, and rescans Tvheadend if updated.

    Returns:
        str: "updated", "unchanged", or "error".
    """
    m3u_full_path = os.path.join(config.m3u_base_path, m3ufile)
    m3u_last_full_path = os.path.join(config.m3u_base_path, f"{m3ufile}.last")

    kodi_client.show_notification(
        "YouTube refresh", f"Starting '{m3ufile}' with '{slfile}'"
    )

    if not run_youtube4tvh_script(config, m3u_full_path, slfile):
        kodi_client.show_notification(
            "YouTube refresh", f"Python script failed for '{m3ufile}'"
        )
        return "error"

    kodi_client.show_notification(
        "YouTube refresh", f"Python completed for '{m3ufile}'"
    )

    if os.path.exists(m3u_last_full_path) and filecmp.cmp(
        m3u_full_path, m3u_last_full_path, shallow=False
    ):
        logging.info("Files are identical.")
        return "unchanged"
    else:
        logging.info("Files are different, initiating Tvheadend update.")
        net_uuid = tvh_client.get_uuid("mpegts/network/grid", "url", m3ufile)
        logging.info("net_uuid = %s", net_uuid)

        if net_uuid:
            mux_uuid = tvh_client.get_uuid("mpegts/mux/grid", "network_uuid", net_uuid)
            logging.info("mux_uuid = %s", mux_uuid)
            if mux_uuid:
                tvh_client.delete_mux(mux_uuid)
                time.sleep(5)

            # Rescan twice to ensure new channels are found
            tvh_client.scan_network(net_uuid)
            time.sleep(5)
            tvh_client.scan_network(net_uuid)
            time.sleep(5)

            # Wait for scan to finish
            logging.info("Waiting for scan to complete...")
            attempt_count = 0
            while attempt_count < 20:
                status = tvh_client.get_mux_scan_status(net_uuid)
                if status and status["scan_state"] == 0:
                    logging.info(
                        "Scan finished. Channels: %s, Services: %s",
                        status["num_chn"],
                        status["num_svc"],
                    )
                    break
                logging.info("Scan in progress (attempt %s)...", attempt_count + 1)
                time.sleep(15)
                attempt_count += 1
            else:
                logging.warning("Scan timed out after 20 attempts.")

            # Get final stats
            final_status = tvh_client.get_mux_scan_status(net_uuid)
            if final_status:
                sr = f"ss={final_status['scan_state']}, ch={final_status['num_chn']}, sv={final_status['num_svc']}"
                logging.info("Final scan result: %s", sr)
            else:
                logging.warning("Could not retrieve final scan status.")

        return "updated"


# --- Global Exception Handler Function ---
# This function is called by sys.excepthook for any unhandled exceptions.
def handle_exception(exc_type, exc_value, exc_traceback):
    """
    Custom exception handler to log uncaught exceptions.
    """
    if issubclass(exc_type, KeyboardInterrupt):
        # Let the standard handler deal with KeyboardInterrupt
        sys.__excepthook__(exc_type, exc_value, exc_traceback)
        return

    # Log the exception with a full traceback
    logging.error("Uncaught exception!", exc_info=(exc_type, exc_value, exc_traceback))


# --------------------ytsearch--------------------


def remove_punctuation_from_set(word_set):
    """
    Removes punctuation from each word in a set using str.translate.

    Args:
        word_set: A set of strings.

    Returns:
        A new set with punctuation removed from each word.
    """
    translator = str.maketrans("", "", string.punctuation)
    return {word.translate(translator) for word in word_set}


def get_ordinal_suffix(day):
    """
    Convert number date style
        1 -> 1st
        2 -> 2nd
        3 -> 3rd etc
    """
    return (
        {1: "st", 2: "nd", 3: "rd"}.get(day % 10, "th")
        if day not in (11, 12, 13)
        else "th"
    )


def transform_number(item):
    """
    add suffix
    """
    try:
        int(item)
        return item + get_ordinal_suffix(int(item))
    except ValueError:
        return item


def Youtube_Search(config, query, max_results=5):
    """
    Searches YouTube for videos matching the given query.
    The video name (title) must match all the search terms.

    Args:
        config (Config): The configuration object.
        query (str): The search term for the YouTube video.
                     This will be used to ensure all individual words
                     are present in the video title.
        max_results (int): The maximum number of results to return (default is 5).

    Returns:
        list: A list of dictionaries, where each dictionary contains
              'title', 'video_id', and 'url' for each found video.
              Returns an empty list if no videos are found or an error occurs.
    """
    try:
        # Build the YouTube service object using values from the config object
        youtube = build(
            config.youtube_api_service_name,
            config.youtube_api_version,
            developerKey=config.youtube_api_key,
        )

        # The YouTube API 'q' parameter searches across title, description, and keywords.
        # While we can't restrict the initial API call to *only* titles,
        # we can post-process the results to ensure title-specific matching.
        # We still use the exact query in quotes for better initial relevance.
        exact_query_for_api = f'"{query}"'

        # Call the search.list method to retrieve results
        search_response = youtube.search().list(
                q=exact_query_for_api,
                part="id,snippet",  # Request video ID and snippet (title, description, thumbnails)
                maxResults=max_results,
                type="video",  # Only search for videos
            ).execute()

        videos = []

        # Convert the original query into a set of lowercased words for efficient checking
        query_words = set(word.lower() for word in query.split() if word)
        logging.info("query words : %s", sorted(query_words))

        for search_result in search_response.get("items", []):
            if search_result["id"]["kind"] == "youtube#video":
                video_id = search_result["id"]["videoId"]
                video_title = search_result["snippet"]["title"]
                video_url = f"https://www.youtube.com/watch?v={video_id}"

                # Post-processing: Check if all words from the original query
                # are present in the video's title (case-insensitive).

                # decode punctuation
                video_title = html.unescape(video_title)
                # remove punctuation
                video_title = video_title.translate(
                    str.maketrans("", "", string.punctuation)
                )

                title_words = set(word.lower() for word in video_title.split() if word)

                # Check if all words in query_words are present in title_words
                if query_words.issubset(title_words):
                    videos.append(
                        {"title": video_title, "video_id": video_id, "url": video_url}
                    )
                else:
                    logging.error("(fail) title_words: %s", title_words)

        return videos

    except HttpError as e:
        logging.error("Exception httpError: %s occurred: %s", e.resp.status, e.content)
        return []
    except Exception as e:
        logging.error("An unexpected error occurred: %s", str(e))
        return []


# ----------------------------------


# --- Main Script Entry Point ---
if __name__ == "__main__":

    # Get the base name of the current Python file (without extension)
    script_name = os.path.splitext(os.path.basename(__file__))[0]
    # Get today's date in YYYY-MM-DD format
    date_str = datetime.date.today().strftime("%Y-%m-%d")
    # Create a log file name using the script name and date
    log_filename = f"{script_name}_{date_str}.log"

    # Configure the logger to write to a file
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s - %(levelname)s - %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        filename=log_filename,
        filemode="a",  # Append to the file instead of overwriting
    )

    # Set the custom exception handler
    sys.excepthook = handle_exception

    if len(sys.argv) < 2:
        logging.error("Usage: python %s.py <m3u_filename>", script_name)
        print(f"Usage: python {script_name}.py <m3u_filename>")
        sys.exit(1)

    m3ufile = sys.argv[1]
    logging.info("Start: %s %s", sys.argv[0], m3ufile)

    # Initialize configuration and clients
    config = Config()
    kodi_client = KodiClient(config.libreelec_ip, config.kodi_jsonrpc_port)
    tvh_client = TvheadendClient(
        config.tvheadend_ip, config.tvheadend_http_port, config.tvheadend_auth
    )
    whatsapp_client = WhatsappClient(
        config.whatsapp_api_key, config.whatsapp_phone_number
    )

    m3u_full_path = os.path.join(config.m3u_base_path, m3ufile)
    m3u_last_full_path = os.path.join(config.m3u_base_path, f"{m3ufile}.last")

    if not os.path.isfile(m3u_full_path):
        logging.error("M3U file %s does not exist.", m3u_full_path)
        sys.exit(1)

    # Copy file for later comparison
    try:
        shutil.copyfile(m3u_full_path, m3u_last_full_path)
    except IOError as e:
        logging.error(
            "Error copying file %s to %s: %s", m3u_full_path, m3u_last_full_path, e
        )
        sys.exit(1)

    # Determine streamlink file based on m3u filename
    slfile = "sl1-480p.sh" if "ZZvirpubquz" in m3ufile else "sl1-720p.sh"

    # Main loop to check for updates until a specific time or file is updated
    attempts = 0
    end_check_time_seconds = config.end_check_time_seconds
    file_status = "unchanged"

    while True:
        now = datetime.datetime.now()
        current_seconds_from_midnight = now.hour * 3600 + now.minute * 60 + now.second

        ###
        #print(attempts)
        #if attempts == 2:
        #    file_status = "updatedXXX"
        #    break
        ###

        if (
            current_seconds_from_midnight >= end_check_time_seconds
            or file_status == "updated"
        ):
            break

        file_status = scan_query(config, kodi_client, tvh_client, m3ufile, slfile)
        attempts += 1
        logging.info("Scan attempt: %s", attempts)
        time.sleep(30)

    # Final summary and notifications
    status_message = "updated" if file_status == "updated" else "Not updated by 20:15"
    whatsapp_text = (
        f"Youtube refresh:\n'{m3ufile}' Refresh:'{attempts}' Update:'{status_message}'"
    )
    whatsapp_client.send_notification(whatsapp_text)

    # Special logic for "virpubquz"
    if "virpubquz" in m3ufile:
        if file_status == "updated":
            # Set a DVR timer
            logging.info("about to set timer")

            tvh_client.set_dvr_timer(
                channel_name="Jay's Virtual Pub Quiz",
                start_time_dt=datetime.datetime.now() + datetime.timedelta(minutes=1),
            )

            kodi_client.show_notification(
                "Timer Set", "DVR timer for Jay's Virtual Pub Quiz has been set."
            )
            logging.info("timer set")
        else:
            logging.info("---M3U not updated, Timer not set, downloading instead")

            # If not recordable from tv then
            #    search and download video from youtube

            # get today day: i.e 21
            current_day = datetime.datetime.now().day
            # pass a str(21), get back "21st" etc
            current_day = transform_number(str(current_day))
            # get todays full month name: April etc
            current_month_name = datetime.datetime.now().strftime("%B")

            # format search query
            search_terms = f"jays quiz live {current_day} {current_month_name}"

            whatsapp_client.send_notification(f"Searching for: {search_terms}")
            kodi_client.show_notification(
                "Searching YouTube", f"Using search terms: {search_terms}"
            )

            found_videos = Youtube_Search(config, search_terms, max_results=10)  # Get up to 10 results

            if found_videos:

                for i, video in enumerate(found_videos):
                    logging.info(
                        "%s   Title: %s   ID: %s   URL: %s",
                        i + 1,
                        video["title"],
                        video["video_id"],
                        video["url"],
                    )

                # Was there an exact match of all the terms
                if len(found_videos) == 1:
                    logging.info("yt-dlp starting download: %s", video["url"])
                    try:
                        result = subprocess.run(
                            [
                                "/usr/local/bin/yt-dlp",
                                "-P /home/pi/recording_source_folder",
                                video["url"],
                            ]
                        )
                        if result.stderr:
                            logging.warning("yt-dlp stderr: %s", result.stderr)

                        logging.info("Download complete")
                        kodi_client.show_notification("Download complete", video["url"])

                    except (FileNotFoundError, subprocess.CalledProcessError) as e:
                        logging.error("Error running yt-dlp script %s", e)
                        kodi_client.show_notification("Error running yt-dlp script", e)

            else:
                logging.error("No videos found matching all terms in the title")
                whatsapp_client.send_notification("No videos found matching all terms in the title")

    else:
        logging.info("Not virpubquz in m3ufile")

    logging.info("Result: %s    Attempts: %s", file_status, attempts)
    logging.info("---end---")
