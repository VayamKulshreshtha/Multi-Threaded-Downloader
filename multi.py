import os
import requests
import threading
import logging
import time
from PyQt5.QtWidgets import QApplication, QWidget, QVBoxLayout, QPushButton, QProgressBar, QTextEdit, QLabel, QLineEdit, QHBoxLayout, QMessageBox
from PyQt5.QtCore import QThread, pyqtSignal
from collections import deque
from PyQt5.QtWidgets import QSlider
from PyQt5.QtCore import Qt
from PyQt5.QtCore import QTimer
import re
from PyQt5.QtCore import QPoint

from PyQt5.QtWidgets import QGridLayout, QFrame

# Configure logging
logging.basicConfig(filename='download.log', level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')

MAX_RETRIES = 100 #5
RETRY_DELAY = 10
TIMEOUT = 30

class DownloadThread(QThread):
    progress_signal = pyqtSignal(int, int, int)  # (total progress, thread_id, part progress)
    speed_signal = pyqtSignal(str)
    log_signal = pyqtSignal(str)
    completed_signal = pyqtSignal()
    connection_established_signal = pyqtSignal()  # New signal for connection established
    error_signal = pyqtSignal(int)  # Emits the part number that had an error


    
    def __init__(self, url, num_threads):
        super().__init__()
        self.url = url
        self.num_threads = num_threads
        self.stop_flag = False
        self.total_downloaded = 0
        self.file_size = 0
        self.start_time = time.time()
        self.speed_history = []  # Store recent speeds
        self.speed_window = 1  # Track speed over the last 1 second
        self.speed_history = deque()  # Store (timestamp, bytes_downloaded)
        self.pause_flag = False
        self.pause_lock = threading.Event()
        self.pause_lock.set()  # Start as unpaused
        self.part_downloaded = {}  # Dictionary to track bytes downloaded for each part


    def get_filename_from_url(self):
        try:
            response = requests.head(self.url, timeout=TIMEOUT)
            if 'content-disposition' in response.headers:
                filename = response.headers['content-disposition'].split("filename=")[-1].strip('"')
            else:
                filename = self.url.split("/")[-1]

            # Remove invalid characters for Windows filenames
            filename = re.sub(r'[<>:"/\\|?*]', '_', filename)
            return filename

        except Exception as e:
            print(f"Error fetching filename with HEAD: {e}. Retrying with GET.")
            with requests.get(self.url, stream=True, timeout=TIMEOUT) as response:
                if 'content-disposition' in response.headers:
                    filename = response.headers['content-disposition'].split("filename=")[-1].strip('"')
                else:
                    filename = self.url.split("/")[-1]

                # Remove invalid characters
                filename = re.sub(r'[<>:"/\\|?*]', '_', filename)
                return filename
    def download_chunk(self, url, start_byte, end_byte, filename, part, session):
        headers = {'Range': f'bytes={start_byte}-{end_byte}'}
        attempt = 0
        self.part_downloaded[part] = 0  # Initialize progress tracking for this part

        while attempt < MAX_RETRIES:
            if self.stop_flag:
                self.log_signal.emit(f"Stopping download for part {part} immediately.")
                return  # Stop retrying if stop is requested

            try:
                response = session.get(url, headers=headers, stream=True, timeout=TIMEOUT)
                response.raise_for_status()
                with open(f'{filename}.part{part}', 'wb') as f:
                    for chunk in response.iter_content(1024):
                        if self.stop_flag:
                            self.log_signal.emit(f"Stopping download for part {part} gracefully.")
                            return

                        self.pause_lock.wait()  # Wait if paused


                            

                        if chunk:
                            f.write(chunk)
                            self.part_downloaded[part] += len(chunk)  # Track per-part progress
                            self.total_downloaded = sum(self.part_downloaded.values())

                            total_progress = int((self.total_downloaded / self.file_size) * 100)
                            part_progress = int((self.part_downloaded[part] / (end_byte - start_byte + 1)) * 100)
                            
                            self.progress_signal.emit(total_progress, part, part_progress)


                            instant_time = time.time()
                            self.speed_history.append((instant_time, len(chunk)))
                            

                            # Remove entries older than 2 seconds
                            while self.speed_history and self.speed_history[0][0] < instant_time - 2:
                                self.speed_history.popleft()

                            # Calculate speed over the last 2 seconds
                            speed_snapshot = list(self.speed_history)  # Create a copy to iterate safely
                            bytes_recent = sum(entry[1] for entry in speed_snapshot)
                            avg_speed = bytes_recent / 2  # Bytes per second

                            # Estimate ETA
                            # Estimate ETA
                            remaining_bytes = self.file_size - self.total_downloaded
                            eta_seconds = remaining_bytes / avg_speed if avg_speed > 0 else float("inf")

                            # Prevent negative ETA
                            if eta_seconds < 0:
                                eta_seconds = 0  # Keep it at zero instead of negative

                            # Convert seconds to minutes & seconds
                            eta_minutes = int(eta_seconds // 60)
                            eta_seconds = int(eta_seconds % 60)

                            # Send signals for speed & ETA
                            if remaining_bytes > 0:
                                self.speed_signal.emit(f"Speed: {avg_speed / 1024:.2f} KB/s | ETA: {eta_minutes}m {eta_seconds}s")
                            else:
                                self.speed_signal.emit(f"Speed: {avg_speed / 1024:.2f} KB/s | Finishing Download")


                return
            except requests.RequestException as e:
                self.log_signal.emit(f"Error downloading part {part} (attempt {attempt + 1}): {e}")
                self.error_signal.emit(part)  # Send error signal for this part

                attempt += 1
                self.part_downloaded[part] = 0  # Reset progress for this part on failure

                time.sleep(RETRY_DELAY)
        self.log_signal.emit(f"Failed to download part {part} after {MAX_RETRIES} attempts.")

    def run(self):
        session = requests.Session()
        download_folder = "Downloads"
    
    # Create the "Downloads" folder if it doesn't exist
        if not os.path.exists(download_folder):
            os.makedirs(download_folder)
    
    # Get the filename and prepend the download folder
        filename = os.path.join(download_folder, self.get_filename_from_url())
        try:
            response = session.head(self.url, timeout=TIMEOUT)
            self.file_size = int(response.headers.get('content-length', 0))
            self.connection_established_signal.emit()  # Emit the signal when connection is established
            if self.file_size == 0:
                raise ValueError("Failed to fetch file size.")
        except Exception as e:
            print(f"Error fetching file size with HEAD: {e}. Retrying with GET.")
            response = session.get(self.url, stream=True, timeout=TIMEOUT)
            self.file_size = int(response.headers.get('content-length', 0))
        
        chunk_size = self.file_size // self.num_threads
        threads = []
        self.start_time = time.time()

        for i in range(self.num_threads):
            start_byte = i * chunk_size
            end_byte = (start_byte + chunk_size - 1) if i < self.num_threads - 1 else self.file_size
            thread = threading.Thread(target=self.download_chunk, args=(self.url, start_byte, end_byte, filename, i, session))
            threads.append(thread)
            thread.start()
        
        for thread in threads:
            thread.join()
        
        if self.stop_flag:
            self.log_signal.emit("Download was stopped. Skipping file merge.")
            return  # Prevent merging if stopped

        with open(filename, 'wb') as final_file:
            for i in range(self.num_threads):
                part_file = f'{filename}.part{i}'
                if os.path.exists(part_file):
                    with open(part_file, 'rb') as f:
                        final_file.write(f.read())
                    os.remove(part_file)
                else:
                    self.log_signal.emit(f"Missing part {i}, file may be incomplete.")
                    return

        
        self.completed_signal.emit()

class DownloadManager(QWidget):
    def __init__(self):
        super().__init__()
        self.drag_position = QPoint()  # Initialize to avoid AttributeError

        self.init_ui()
        self.setAcceptDrops(True)  # Enable drag-and-drop
        self.setWindowFlags(Qt.FramelessWindowHint)
        self.setFixedWidth(650)  # ✅ Fixes only the width, height is still dynamic

    def init_ui(self):
        layout = QVBoxLayout()
        self.setup_custom_title_bar()
        layout.addWidget(self.title_bar)
        self.url_label = QLabel("File URL:")
        self.url_label.setStyleSheet("font-size: 18px;")

        self.url_input = QLineEdit()
        self.threads_label = QLabel("Number of Threads:")
        self.threads_label.setStyleSheet("font-size: 18px;")

        self.threads_slider = QSlider()
        self.threads_slider.setFixedHeight(40)  # Increase height further
        self.setStyleSheet("""
    QWidget {
        background-color: #2C001E;
        color: #E5E5E5;
        font-family: Ubuntu, sans-serif;
    }
    QLabel {
        font-size: 18px;  /* Increased from 16px */
    }
    QLineEdit {
        background-color: #3A1C31;
        border: 1px solid #E95420;
        border-radius: 8px;
        padding: 10px;  /* More padding */
        font-size: 18px;  /* Bigger text */
        color: white;
    }
    QSlider::groove:horizontal {
        height: 10px;  /* Thicker slider */
        background: #333;
        border-radius: 5px;
    }
    QSlider::sub-page:horizontal {
        background: #E95420;
        border-radius: 5px;
    }
    QSlider::handle:horizontal {
        background: white;
        width: 20px;  /* Bigger handle */
        height: 20px;
        border-radius: 10px;
        margin: -6px 0;
    }
    /* Greyed-out (disabled) slider without ugly box */
    QSlider::groove:horizontal:disabled {
        background: #555;  /* Dark grey groove */
    }
    QSlider::sub-page:horizontal:disabled {
        background: #777;  /* Lighter grey progress */
    }
    QSlider::handle:horizontal:disabled {
        background: #999;  /* Faded grey handle */
    }            
    QPushButton {
        background: qlineargradient(spread:pad, x1:0, y1:0, x2:1, y2:1, stop:0 #EB3349, stop:0.51 #F45C43, stop:1 #EB3349);
        color: white;
        font-weight: bold;
        border-radius: 8px;
        padding: 12px 14px;  /* More padding */
        font-size: 18px;  /* Bigger text */
    }
    QPushButton:hover {
        background: qlineargradient(spread:pad, x1:0, y1:0, x2:1, y2:1, stop:0 #F45C43, stop:0.51 #EB3349, stop:1 #F45C43);
    }
    QPushButton:disabled {
        background-color: #4A4A4A; /* Muted grey for disabled state */
    }
    QProgressBar {
        border: 1px solid #444;
        background: #3A1C31;
        height: 35px;  /* Slightly taller */
        text-align: center; /* Center the percentage text */
        font-size: 20px; /* Make the percentage text bigger */
        color: white; /* Ensure visibility */
    }
    QProgressBar::chunk {
        background-color: #E95420;
        width: 1px;  /* Bigger chunks */
    }
    QTextEdit {
        background-color: #1E0015;
        border: 1px solid #E95420;
        color: white;
        font-size: 18px;  /* Bigger text */
        padding: 8px;  /* More padding */
    }
""")


        self.threads_slider.setOrientation(Qt.Horizontal)
        self.threads_slider.setMinimum(1)  # Minimum threads
        self.threads_slider.setMaximum(200)  # Maximum threads
        self.threads_slider.setValue(4)  # Default threads
        
        self.threads_slider.setTickPosition(QSlider.TicksBelow)
        self.threads_slider.setTickInterval(1)

        self.threads_value_label = QLabel("4")  # Label to display slider value
        self.threads_value_label.setStyleSheet("font-size: 18px;")

        def adjust_slider_value(value):
            adjusted_value = max(2, (value // 2) * 2)  # Ensures multiples of 2
            self.threads_slider.blockSignals(True)  # Prevents infinite loop
            self.threads_slider.setValue(adjusted_value)
            self.threads_slider.blockSignals(False)
            self.threads_value_label.setText(str(adjusted_value))

            # Show warning if value exceeds 65, else hide it
            # Show different warnings based on thread count
            # Show different warnings based on thread count
            if adjusted_value > 180:
                self.warning_label.setText("if you aint on NASA PC, dont even try this")
                self.warning_label.setVisible(True)
            elif adjusted_value > 160:
                self.warning_label.setText("BRO WHAT?? FBI OPEN UP 🚨🚨🚨")
                self.warning_label.setVisible(True)
            elif adjusted_value > 130:
                self.warning_label.setText("you tryna DDoS the server or what? 💀")
                self.warning_label.setVisible(True)
            elif adjusted_value > 100:
                self.warning_label.setText("Nah dawg you gotta be abusing the server")
                self.warning_label.setVisible(True)
            elif adjusted_value > 65:
                self.warning_label.setText("Warning: High thread count may affect performance")
                self.warning_label.setVisible(True)
            else:
                self.warning_label.setVisible(False)



        self.threads_slider.valueChanged.connect(adjust_slider_value)
                
        self.start_button = QPushButton("Download")
        self.stop_button = QPushButton("Stop")
        self.pause_button = QPushButton("Pause")
        self.pause_button.setEnabled(False)
        self.pause_button.clicked.connect(self.pause_download)

        self.progress_bar = QProgressBar()
        self.progress_bar.setValue(0)
        self.progress_bar.setRange(0, 100)
        self.log_window = QTextEdit()
        self.log_window.setReadOnly(True)
        self.log_window.setVisible(False)  # Hide console initially
        self.stop_button.setEnabled(False)
        self.setFocusPolicy(Qt.StrongFocus)  # Allows detecting key events

        #button sizes
        self.speed_label = QLabel("Speed: N/A")
        self.speed_label.setStyleSheet("font-size: 17px;")

        self.block_grid = QGridLayout()

        self.toggle_console_button = QPushButton("Toggle Console")
        self.toggle_console_button.clicked.connect(self.toggle_console)


        self.blocks = []

        
        self.start_button.clicked.connect(self.start_download)
        self.stop_button.clicked.connect(self.stop_download)
        
        input_layout = QVBoxLayout()  # Stack inputs vertically
        input_layout.addWidget(self.url_label)
        input_layout.addWidget(self.url_input)
        input_layout.addWidget(self.threads_label)
        thread_slider_layout = QHBoxLayout()
        thread_slider_layout.addWidget(self.threads_slider)
        thread_slider_layout.addWidget(self.threads_value_label)

        self.warning_label = QLabel("Warning: High thread count may affect performance")
        self.warning_label.setStyleSheet("color: red; font-style: italic;")
        self.warning_label.setVisible(False)  # Initially hidden

        input_layout.addLayout(thread_slider_layout)
        input_layout.addWidget(self.warning_label)  # Add below the slider


        button_layout = QHBoxLayout()  # Arrange buttons side by side
        button_layout.addWidget(self.start_button)
        button_layout.addWidget(self.stop_button)
        button_layout.addWidget(self.pause_button)

        button_layout.addWidget(self.toggle_console_button)

        layout.addLayout(input_layout)
        layout.addSpacing(10)  # Adds 10 pixels of space
        layout.addLayout(button_layout)
        layout.addSpacing(10)
        layout.addWidget(self.progress_bar)
        layout.addSpacing(10)
        layout.addWidget(self.speed_label)
        layout.addSpacing(10)
        layout.addLayout(self.block_grid)
        

        layout.addSpacing(10)
        layout.addWidget(self.log_window)

        self.setLayout(layout)
        self.setWindowTitle("Multi-Threaded Downloader")
    def setup_custom_title_bar(self):
        self.title_bar = QWidget()
        self.title_bar.setFixedHeight(65)  # Increased height
        self.title_bar.setStyleSheet("""
            QWidget {
                background-color: #2C001E;
            }
        """)

        self.title_label = QLabel("Multi-Threaded Downloader")
        self.title_label.setAlignment(Qt.AlignCenter)
        self.title_label.setStyleSheet("color: white; font-size: 20px; font-weight: bold;")

        self.close_button = QPushButton("×")
        self.close_button.setStyleSheet("""
            QPushButton {
                border: none;
                width: 25px;
                height: 25px;
                border-radius: 17px;
                background-color: #333;
                color: white;
                font-weight: bold;
                font-size: 24px;
            }
            QPushButton:hover {
                background-color: red;
            }
        """)
        self.close_button.clicked.connect(self.close)

        self.min_button = QPushButton("-")
        self.min_button.setStyleSheet("""
            QPushButton {
                border: none;
                width: 25px;
                height: 25px;
                border-radius: 17px;
                background-color: #333;
                color: white;
                font-weight: bold;
                font-size: 24px;
            }
            QPushButton:hover {
                background-color: gray;
            }
        """)
        self.min_button.clicked.connect(self.showMinimized)

        title_layout = QHBoxLayout()
        title_layout.addWidget(self.title_label, alignment=Qt.AlignCenter)
        title_layout.addStretch()
        title_layout.addWidget(self.min_button)
        title_layout.addWidget(self.close_button)

        self.title_bar.setLayout(title_layout)



    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.drag_position = event.globalPos() - self.frameGeometry().topLeft()
            event.accept()

    def mouseMoveEvent(self, event):
        if event.buttons() == Qt.LeftButton:
            self.move(event.globalPos() - self.drag_position)
            event.accept()    
    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Shift:
            self.threads_slider.setMaximum(1000)  # Unlock up to 500

    def keyReleaseEvent(self, event):
        if event.key() == Qt.Key_Shift:
            if self.threads_slider.value() <= 200:
                self.threads_slider.setMaximum(200)  # Restore limit only if value is within range

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event):
        urls = event.mimeData().urls()
        if urls:
            dropped_url = urls[0].toString()
            self.url_input.setText(dropped_url)


    def set_downloading_text(self):
        self.start_button.setText("Downloading...")  # Change to "Downloading"

    
    def start_download(self):
        url = self.url_input.text().strip()
        if not url:
            QMessageBox.warning(self, "Error", "Please enter a valid URL")
            return
        try:
            num_threads = self.threads_slider.value()
        except ValueError:
            QMessageBox.warning(self, "Error", "Invalid number of threads")
            return
        if num_threads > 65:
            warning_msg = (
                "Using a high thread count may boost your download speed, "
                "but it can also cause failures and retries. Only use this if your speeds are unsatisfactory "
                "or the server is throttling you heavily."
            )
            reply = QMessageBox.warning(self, "High Thread Count Warning", warning_msg, QMessageBox.Ok | QMessageBox.Cancel)
            if reply == QMessageBox.Cancel:
                return  # Stop the download if the user cancels
            
        self.start_button.setText("Connecting...")  # Set text to "Connecting"
        try:
            response = requests.head(url, timeout=TIMEOUT)
            response.raise_for_status()  # Raise an error if the request fails
        except requests.RequestException:
            QMessageBox.critical(self, "Connection Error", "Failed to connect to the server. Please check the URL or your connection.")
            self.start_button.setText("Download")  # Set text to "Connecting"

            return

        self.start_button.setEnabled(False)
        self.threads_slider.setEnabled(False)
        self.pause_button.setEnabled(True)

        self.stop_button.setEnabled(True)
        # Clear old blocks before adding new ones
        for i in reversed(range(self.block_grid.count())):
            widget = self.block_grid.itemAt(i).widget()
            if widget:
                widget.setParent(None)

        self.blocks = []  # Reset blocks list

        # Adjust row limit based on thread count
        if num_threads > 500:
            row_limit = 50
        elif num_threads > 200:
            row_limit = 20
        else:
            row_limit = 10

        for i in range(num_threads):
            block = QFrame()
            block.setStyleSheet("background-color: rgb(200, 200, 200); border: 1px solid white;")
            block.setFixedSize(25, 25)  # Adjust size as needed
            self.blocks.append(block)
            row = i // row_limit  # Determine row index based on row limit
            col = i % row_limit   # Determine column index based on row limit
            self.block_grid.addWidget(block, row, col)  # Arrange in grid


        self.download_thread = DownloadThread(url, num_threads)
        self.download_thread.connection_established_signal.connect(self.set_downloading_text)  # Connect new signal

        self.download_thread.progress_signal.connect(self.update_progress)
        self.download_thread.speed_signal.connect(self.update_speed)
        self.download_thread.log_signal.connect(self.update_log)
        self.download_thread.completed_signal.connect(self.download_complete)
        self.download_thread.error_signal.connect(self.flash_error)

        self.progress_bar.setValue(0)
        self.log_window.clear()
        self.download_thread.start()
        self.adjustSize()  # Dynamically resize the window

    def stop_download(self):
        if hasattr(self, 'download_thread') and self.download_thread.isRunning():
            self.download_thread.stop_flag = True  # Request graceful stop
            self.start_button.setText("Download")  

            self.stop_button.setText("Stopping...")  # Show stopping state
            self.stop_button.setEnabled(False)  # Disable stop button to prevent multiple presses
            self.start_button.setEnabled(False)  # Keep start button disabled
            self.pause_button.setEnabled(False)
            self.pause_button.setText("Pause")  # Reset pause button

            # Instead of forcefully terminating, wait asynchronously
            self.download_thread.finished.connect(self.clean_up_after_stop)
    def pause_download(self):
        if self.download_thread and self.download_thread.isRunning():
            if self.download_thread.pause_flag:
                self.download_thread.pause_flag = False
                self.download_thread.pause_lock.set()  # Resume
                self.pause_button.setText("Pause")
                self.update_log("Download resumed.")
            else:
                self.download_thread.pause_flag = True
                self.download_thread.pause_lock.clear()  # Pause
                self.pause_button.setText("Resume Download")
                self.update_log("Download paused.")


    def clean_up_after_stop(self):
        """ Cleanup partial files after stopping the download. """
        filename = os.path.join("Downloads", self.download_thread.get_filename_from_url())
        for i in range(self.download_thread.num_threads):
            part_file = f"{filename}.part{i}"
            if os.path.exists(part_file):
                try:
                    os.remove(part_file)
                    self.update_log(f"Deleted partial file: {part_file}")
                except Exception as e:
                    self.update_log(f"Failed to delete {part_file}: {e}")

        self.download_thread = None  
        self.update_log("Download stopped gracefully.")

        # Re-enable start button and reset stop button after cleanup is fully done
        self.start_button.setEnabled(True)  
        self.stop_button.setText("Stop")  
        self.stop_button.setEnabled(False)  
        self.threads_slider.setEnabled(True)





    
    def update_progress(self, total_value, part, part_value):
        self.progress_bar.setValue(total_value)  # Update overall progress bar

        if part is not None and 0 <= part < len(self.blocks):  
            # Ensure part_value is within 0-100
            part_value = max(0, min(100, part_value))  

            # Transition from light grey (200,200,200) to green (0,255,0)
            red_value = max(0, min(200 - int(200 * (part_value / 100)), 255))  
            green_value = max(0, min(200 + int(55 * (part_value / 100)), 255))  
            blue_value = max(0, min(200 - int(200 * (part_value / 100)), 255))  

            self.blocks[part].setStyleSheet(
                f"background-color: rgb({red_value}, {green_value}, {blue_value}); border: 1px solid white;"
            )

    def flash_error(self, part):
        if part is not None and 0 <= part < len(self.blocks):
            block = self.blocks[part]
            block.setStyleSheet("background-color: rgba(255, 0, 0, 255); border: 1px solid white;")  # Full Red

            def fade_red(opacity=255):
                if opacity > 0:
                    block.setStyleSheet(f"background-color: rgba(255, 0, 0, {opacity}); border: 1px solid white;")
                    QTimer.singleShot(50, lambda: fade_red(opacity - 25))  # Reduce red opacity gradually
                else:
                    self.update_progress(self.progress_bar.value(), part, 0)  # Restore normal block state

            fade_red()  # Start fading effect

    def toggle_blocks(self):
        is_visible = self.blocks[0].isVisible() if self.blocks else False
        for block in self.blocks:
            block.setVisible(not is_visible)
        self.adjustSize()  # Dynamically resize the window

    def toggle_console(self):
        self.log_window.setVisible(not self.log_window.isVisible())
        self.adjustSize()  # Dynamically resize the window




    
    def update_speed(self, speed_info):
        # Expected format: "Speed: X KB/s | ETA: Ym Zs"
        if "ETA" in speed_info:
            parts = speed_info.split("|")
            speed_part = parts[0].strip()  # Extract speed
            eta_part = parts[1].strip() if len(parts) > 1 else "ETA: N/A"  # Extract ETA if available

            # Extract speed value
            speed_value_kbps = float(speed_part.split()[1])  # Speed in KB/s
            speed_value_mbps = speed_value_kbps / 1024  # Convert KB/s to MB/s

            # Convert total downloaded size to MB
            total_downloaded_mb = self.download_thread.total_downloaded / (1024 * 1024)
            file_size_mb = self.download_thread.file_size / (1024 * 1024)

            # Format speed display
            if speed_value_kbps >= 1000:
                speed_text = f"Speed: {speed_value_mbps:.2f} MB/s"
            else:
                speed_text = f"Speed: {speed_value_kbps:.2f} KB/s"

            # Format progress display
            progress_text = f"Downloaded: {total_downloaded_mb:.2f} MB / {file_size_mb:.2f} MB"

            # Update UI
            self.speed_label.setText(f"{speed_text} | {progress_text} | {eta_part}")

        else:
            self.speed_label.setText(speed_info)  # Fallback if ETA is missing


    
    def update_log(self, message):
        self.log_window.append(message)
    
    def download_complete(self):
        QMessageBox.information(self, "Download Complete", "File downloaded successfully.")
        self.start_button.setText("Download")  
        self.start_button.setEnabled(True)
        self.stop_button.setEnabled(False)
        self.threads_slider.setEnabled(True)
        self.pause_button.setEnabled(False)
    

if __name__ == "__main__":
    app = QApplication([])
    window = DownloadManager()
    window.show()
    app.exec_()