import os
import sys
import subprocess
import threading
import json
import time
import collections
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

import matplotlib
matplotlib.use("TkAgg")
import matplotlib.pyplot as plt
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg

# -------------------------
# CWrapper (reads JSON from cn.exe stdout)
# -------------------------
class CWrapper:
    def __init__(self, exe_path="cn.exe", port=8888):
        self.exe = exe_path
        self.port = port
        self.proc = None

    def _start_process(self, args, stdout_callback=None, stderr_callback=None):
        try:
            self.proc = subprocess.Popen(
                args,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1
            )
        except Exception as e:
            return False, str(e)

        def read_stdout():
            try:
                for line in self.proc.stdout:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        obj = json.loads(line)
                        if stdout_callback:
                            stdout_callback(obj)
                    except json.JSONDecodeError:
                        continue
            except Exception:
                pass

        def read_stderr():
            try:
                for line in self.proc.stderr:
                    line = line.strip()
                    if not line:
                        continue
                    if stderr_callback:
                        stderr_callback(line)
            except Exception:
                pass

        t1 = threading.Thread(target=read_stdout, daemon=True)
        t2 = threading.Thread(target=read_stderr, daemon=True)
        t1.start(); t2.start()
        return True, None

    def send_file(self, filename, receiver_ip, traffic_ms, stats_cb, done_cb):
        cmd = [self.exe, "--send", "--file", filename, "--ip", receiver_ip, "--port", str(self.port)]
        if traffic_ms and traffic_ms > 0:
            cmd += ["--traffic", str(int(traffic_ms))]
        ok, err = self._start_process(cmd, stdout_callback=lambda s: stats_cb(s), stderr_callback=lambda e: done_cb(error=e))
        if not ok:
            done_cb(error=err)
            return

        def watcher():
            self.proc.wait()
            rc = self.proc.returncode
            if rc == 0:
                done_cb(success=True)
            else:
                done_cb(error=f"Process exited with code {rc}")
        threading.Thread(target=watcher, daemon=True).start()

    def receive_file(self, outdir, traffic_ms, stats_cb, saved_cb, done_cb):
        cmd = [self.exe, "--recv", "--port", str(self.port), "--outdir", outdir]
        if traffic_ms and traffic_ms > 0:
            cmd += ["--traffic", str(int(traffic_ms))]
        def stderr_parse(line):
            if line.startswith("SAVED:"):
                saved_path = line.split("SAVED:", 1)[1].strip()
                saved_cb(saved_path)
            elif line.startswith("ERR:"):
                done_cb(error=line)
        ok, err = self._start_process(cmd, stdout_callback=lambda s: stats_cb(s), stderr_callback=stderr_parse)
        if not ok:
            done_cb(error=err)
            return

        def watcher():
            self.proc.wait()
            rc = self.proc.returncode
            if rc == 0:
                done_cb(success=True)
            else:
                done_cb(error=f"Process exited with code {rc}")
        threading.Thread(target=watcher, daemon=True).start()

    def stop(self):
        try:
            if self.proc and self.proc.poll() is None:
                self.proc.terminate()
        except Exception:
            pass

# -------------------------
# Main GUI - Minimalist Classic Design
# -------------------------
class FileTransferApp:
    def __init__(self, root):
        self.root = root
        self.root.title("Network File Transfer Analyzer")
        self.root.geometry("1400x900")
        self.root.configure(bg='#f5f5f5')

        # Configure style for classic look
        self.style = ttk.Style()
        self.style.configure('TFrame', background='#f5f5f5')
        self.style.configure('TLabel', background='#f5f5f5', font=('Segoe UI', 10))
        self.style.configure('Title.TLabel', background='#f5f5f5', font=('Segoe UI', 12, 'bold'))
        self.style.configure('TButton', font=('Segoe UI', 11), padding=10)
        self.style.configure('Large.TButton', font=('Segoe UI', 12, 'bold'), padding=15)
        
        # Configure progressbar style properly
        self.style.configure('Custom.Vertical.TProgressbar', thickness=20)

        self.wrapper = CWrapper(exe_path="cn.exe", port=8888)
        self.selected_file = ""
        self.received_path = ""
        self.transfer_active = False
        self.traffic_active = False
        self.traffic_delay = 100

        # Plot history settings
        self.max_history_seconds = 60.0
        self.max_points = 2000
        self.time_deque = collections.deque(maxlen=self.max_points)
        self.rtt_deque = collections.deque(maxlen=self.max_points)
        self.tp_deque = collections.deque(maxlen=self.max_points)
        self.bandwidth_deque = collections.deque(maxlen=self.max_points)
        self.efficiency_deque = collections.deque(maxlen=self.max_points)

        # Clumsy management
        self.clumsy_proc = None
        self.clumsy_cli_supported = None
        
        self.live_update_id = None

        self._build_ui()
        self.root.after(100, self._delayed_probe_clumsy_cli)
        self._live_update_graph()

    def _build_ui(self):
        # Main container with classic layout
        main_container = ttk.Frame(self.root)
        main_container.pack(fill='both', expand=True, padx=20, pady=20)

        # Left panel - Controls
        left_panel = ttk.Frame(main_container, width=400)
        left_panel.pack(side='left', fill='y', padx=(0, 20))
        left_panel.pack_propagate(False)

        # Right panel - Graphs
        right_panel = ttk.Frame(main_container)
        right_panel.pack(side='right', fill='both', expand=True)

        # ========== LEFT PANEL CONTROLS ==========
        
        # File Transfer Section
        transfer_frame = ttk.LabelFrame(left_panel, text="File Transfer", padding=15)
        transfer_frame.pack(fill='x', pady=(0, 15))

        # File Selection
        ttk.Button(transfer_frame, text="📁 Select File to Send", 
                  command=self.select_file, style='Large.TButton').pack(fill='x', pady=5)
        
        self.file_info_label = ttk.Label(transfer_frame, text="No file selected", 
                                        font=('Segoe UI', 9), foreground='#666666')
        self.file_info_label.pack(pady=5)

        # IP Configuration
        ip_frame = ttk.Frame(transfer_frame)
        ip_frame.pack(fill='x', pady=10)
        ttk.Label(ip_frame, text="Receiver IP:").pack(side='left')
        self.ip_entry = ttk.Entry(ip_frame, width=15, font=('Segoe UI', 10))
        self.ip_entry.insert(0, "127.0.0.1")
        self.ip_entry.pack(side='left', padx=(10, 0))

        # Transfer Buttons
        btn_frame = ttk.Frame(transfer_frame)
        btn_frame.pack(fill='x', pady=10)
        
        self.send_btn = ttk.Button(btn_frame, text="🚀 Start Sending", 
                                  command=self.start_sending, style='Large.TButton')
        self.send_btn.pack(side='left', fill='x', expand=True, padx=(0, 5))
        
        self.recv_btn = ttk.Button(btn_frame, text="📥 Start Receiving", 
                                  command=self.start_receiving, style='Large.TButton')
        self.recv_btn.pack(side='right', fill='x', expand=True, padx=(5, 0))

        # Progress Bars - FIXED: Use standard style
        self.sender_progress = ttk.Progressbar(transfer_frame, mode='determinate', length=300)
        self.sender_progress.pack(fill='x', pady=5)
        
        self.receiver_progress = ttk.Progressbar(transfer_frame, mode='determinate', length=300)
        self.receiver_progress.pack(fill='x', pady=5)

        # Status Labels
        self.sender_status = ttk.Label(transfer_frame, text="Ready", foreground='#0066cc')
        self.sender_status.pack(pady=2)
        
        self.receiver_status = ttk.Label(transfer_frame, text="Ready", foreground='#0066cc')
        self.receiver_status.pack(pady=2)

        # Open File Button
        self.open_btn = ttk.Button(transfer_frame, text="📂 Open Received File", 
                                  command=self.open_received_file, state="disabled")
        self.open_btn.pack(fill='x', pady=(10, 0))

        # Network Control Section
        network_frame = ttk.LabelFrame(left_panel, text="Network Control", padding=15)
        network_frame.pack(fill='x', pady=(0, 15))

        # Large Traffic Control Buttons
        traffic_btn_frame = ttk.Frame(network_frame)
        traffic_btn_frame.pack(fill='x', pady=10)
        
        self.add_traffic_btn = ttk.Button(traffic_btn_frame, text="🛑 SIMULATE NETWORK CONGESTION", 
                                         command=self.add_traffic, style='Large.TButton')
        self.add_traffic_btn.pack(fill='x', pady=5)
        
        self.remove_traffic_btn = ttk.Button(traffic_btn_frame, text="🚀 RESTORE NORMAL NETWORK", 
                                           command=self.remove_traffic, style='Large.TButton', state="disabled")
        self.remove_traffic_btn.pack(fill='x', pady=5)

        self.traffic_status_label = ttk.Label(network_frame, text="Network: Normal", 
                                             font=('Segoe UI', 10, 'bold'), foreground='#008000')
        self.traffic_status_label.pack(pady=5)

        # Statistics Section
        stats_frame = ttk.LabelFrame(left_panel, text="Live Statistics", padding=15)
        stats_frame.pack(fill='x')

        # Create a grid for stats
        stats_grid = ttk.Frame(stats_frame)
        stats_grid.pack(fill='x')

        # Column 1
        self.time_label = ttk.Label(stats_grid, text="Time: 0.0s", font=('Segoe UI', 10))
        self.time_label.grid(row=0, column=0, sticky='w', pady=3)
        
        self.throughput_label = ttk.Label(stats_grid, text="Speed: 0 MB/s", font=('Segoe UI', 10))
        self.throughput_label.grid(row=1, column=0, sticky='w', pady=3)
        
        self.rtt_label = ttk.Label(stats_grid, text="RTT: 0 ms", font=('Segoe UI', 10))
        self.rtt_label.grid(row=2, column=0, sticky='w', pady=3)

        # Column 2
        self.remaining_label = ttk.Label(stats_grid, text="Remaining: --", font=('Segoe UI', 10))
        self.remaining_label.grid(row=0, column=1, sticky='w', pady=3, padx=(20, 0))
        
        self.bandwidth_label = ttk.Label(stats_grid, text="Bandwidth: 0 Mbps", font=('Segoe UI', 10))
        self.bandwidth_label.grid(row=1, column=1, sticky='w', pady=3, padx=(20, 0))
        
        self.efficiency_label = ttk.Label(stats_grid, text="Efficiency: 0%", font=('Segoe UI', 10))
        self.efficiency_label.grid(row=2, column=1, sticky='w', pady=3, padx=(20, 0))

        # ========== RIGHT PANEL GRAPHS ==========
        
        # Configure matplotlib for clean, professional look
        plt.rcParams['font.family'] = 'Segoe UI'
        plt.rcParams['font.size'] = 9
        plt.rcParams['axes.grid'] = True
        plt.rcParams['grid.alpha'] = 0.3
        plt.rcParams['axes.facecolor'] = '#f8f8f8'
        
        self.fig, ((self.ax_rtt, self.ax_tp), (self.ax_bw, self.ax_eff)) = plt.subplots(2, 2, figsize=(12, 8))
        self.fig.set_facecolor('#f5f5f5')
        self.fig.tight_layout(pad=4.0)
        
        # RTT Graph
        self.ax_rtt.set_title("Round Trip Time (ms)", fontweight='bold', pad=10)
        self.ax_rtt.set_ylabel("RTT (ms)")
        self.line_rtt, = self.ax_rtt.plot([], [], 'r-', linewidth=2, label='RTT')
        self.ax_rtt.legend(frameon=True, facecolor='white')
        
        # Throughput Graph
        self.ax_tp.set_title("Transfer Speed (MB/s)", fontweight='bold', pad=10)
        self.ax_tp.set_ylabel("MB/s")
        self.line_tp, = self.ax_tp.plot([], [], 'g-', linewidth=2, label='Speed')
        self.ax_tp.legend(frameon=True, facecolor='white')
        
        # Bandwidth Graph
        self.ax_bw.set_title("Bandwidth Utilization (Mbps)", fontweight='bold', pad=10)
        self.ax_bw.set_ylabel("Mbps")
        self.ax_bw.set_xlabel("Time (s)")
        self.line_bw, = self.ax_bw.plot([], [], 'b-', linewidth=2, label='Bandwidth')
        self.ax_bw.legend(frameon=True, facecolor='white')
        
        # Efficiency Graph
        self.ax_eff.set_title("Transfer Efficiency (%)", fontweight='bold', pad=10)
        self.ax_eff.set_ylabel("Efficiency %")
        self.ax_eff.set_xlabel("Time (s)")
        self.line_eff, = self.ax_eff.plot([], [], 'm-', linewidth=2, label='Efficiency')
        self.ax_eff.legend(frameon=True, facecolor='white')
        
        # Remove top and right spines for cleaner look
        for ax in [self.ax_rtt, self.ax_tp, self.ax_bw, self.ax_eff]:
            ax.spines['top'].set_visible(False)
            ax.spines['right'].set_visible(False)
        
        self.canvas = FigureCanvasTkAgg(self.fig, master=right_panel)
        self.canvas.get_tk_widget().pack(fill='both', expand=True)

    # ========== TRAFFIC CONTROL METHODS ==========
    def _delayed_probe_clumsy_cli(self):
        threading.Thread(target=self._probe_clumsy_cli, daemon=True).start()

    def add_traffic(self):
        path = "clumsy.exe"
        if not os.path.exists(path):
            messagebox.showerror("Clumsy not found", "Please ensure clumsy.exe is in the same folder")
            return

        self.stop_clumsy()

        if self.clumsy_cli_supported:
            args = [path, "--filter", "tcp and port 8888", "--lag", "100", "--drop", "5", "--jitter", "50", "--start"]
            try:
                self.clumsy_proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                self.traffic_active = True
                self._update_traffic_status("Network: Congested", "#cc0000")
                self._update_button_states()
                threading.Thread(target=self._monitor_clumsy_process, daemon=True).start()
                return
            except Exception as e:
                print(f"Clumsy auto-start failed: {e}")

        try:
            subprocess.Popen([path])
            self.traffic_active = True
            self._update_traffic_status("Network: Manual Mode", "#cc6600")
            self._update_button_states()
        except Exception as e:
            messagebox.showerror("Clumsy Error", f"Could not start Clumsy: {e}")

    def remove_traffic(self):
        self.stop_clumsy()
        self.traffic_active = False
        self._update_traffic_status("Network: Normal", "#008000")
        self._update_button_states()

    def _update_button_states(self):
        if self.traffic_active:
            self.add_traffic_btn.config(state="disabled")
            self.remove_traffic_btn.config(state="normal")
        else:
            self.add_traffic_btn.config(state="normal")
            self.remove_traffic_btn.config(state="disabled")

    def _update_traffic_status(self, text, color):
        def upd():
            self.traffic_status_label.config(text=text, foreground=color)
        self.root.after(0, upd)

    def _probe_clumsy_cli(self):
        try:
            path = "clumsy.exe"
            if not os.path.exists(path):
                self.clumsy_cli_supported = False
                return
            
            res = subprocess.run([path, "--help"], capture_output=True, text=True, timeout=2)
            out = (res.stdout or "") + (res.stderr or "")
            self.clumsy_cli_supported = any(x in out for x in ["--filter", "usage", "--lag", "--drop"])
        except Exception:
            self.clumsy_cli_supported = False

    def stop_clumsy(self):
        if self.clumsy_proc and self.clumsy_proc.poll() is None:
            try:
                self.clumsy_proc.terminate()
                self.clumsy_proc.wait(timeout=3)
            except Exception:
                try:
                    self.clumsy_proc.kill()
                except Exception:
                    pass
            self.clumsy_proc = None

    def _monitor_clumsy_process(self):
        if not self.clumsy_proc:
            return
        self.clumsy_proc.wait()
        def upd():
            if self.traffic_active:
                self.traffic_active = False
                self._update_traffic_status("Network: Normal", "#008000")
                self._update_button_states()
            self.clumsy_proc = None
        self.root.after(0, upd)

    # ========== FILE TRANSFER METHODS ==========
    def select_file(self):
        path = filedialog.askopenfilename()
        if path:
            self.selected_file = path
            filename = os.path.basename(path)
            size_mb = os.path.getsize(path) / (1024 * 1024)
            self.file_info_label.config(text=f"{filename}\n{size_mb:.2f} MB")

    def start_sending(self):
        if not self.selected_file:
            messagebox.showwarning("No File", "Please select a file to send")
            return
        self._reset_graph_history()
        self.transfer_active = True
        self.send_btn.config(state="disabled")
        self.sender_status.config(text="Sending...", foreground='#cc6600')
        threading.Thread(target=self._send_thread, daemon=True).start()

    def _send_thread(self):
        def stats_cb(stats):
            self.root.after(0, self._on_stats_update, stats)
        def done_cb(success=False, error=None):
            self.transfer_active = False
            self.root.after(0, lambda: self.send_btn.config(state="normal"))
            if error:
                self.root.after(0, lambda: self.sender_status.config(text=f"Error: {error}", foreground='#cc0000'))
            else:
                self.root.after(0, lambda: self.sender_status.config(text="Transfer Complete", foreground='#008000'))
        
        current_delay = self.traffic_delay if self.traffic_active else 0
        self.wrapper.send_file(self.selected_file, self.ip_entry.get(), current_delay, stats_cb, done_cb)

    def start_receiving(self):
        self._reset_graph_history()
        self.transfer_active = True
        self.recv_btn.config(state="disabled")
        self.receiver_status.config(text="Receiving...", foreground='#cc6600')
        threading.Thread(target=self._recv_thread, daemon=True).start()

    def _recv_thread(self):
        def stats_cb(stats):
            self.root.after(0, self._on_stats_update, stats)
        def saved_cb(path):
            self.received_path = path
            self.root.after(0, lambda: self.open_btn.config(state="normal"))
        def done_cb(success=False, error=None):
            self.transfer_active = False
            self.root.after(0, lambda: self.recv_btn.config(state="normal"))
            if error:
                self.root.after(0, lambda: self.receiver_status.config(text=f"Error: {error}", foreground='#cc0000'))
            else:
                self.root.after(0, lambda: self.receiver_status.config(text="File Received", foreground='#008000'))
        
        outdir = os.path.join(os.getcwd(), "received_files")
        os.makedirs(outdir, exist_ok=True)
        current_delay = self.traffic_delay if self.traffic_active else 0
        self.wrapper.receive_file(outdir, current_delay, stats_cb, saved_cb, done_cb)

    def open_received_file(self):
        if self.received_path and os.path.exists(self.received_path):
            try:
                os.startfile(self.received_path)
            except Exception as e:
                messagebox.showerror("Open Error", f"Could not open file: {e}")

    # ========== STATS & GRAPHING METHODS ==========
    def _on_stats_update(self, stats):
        try:
            self._update_ui(stats)
            self._append_graph_point(stats)
        except Exception as e:
            print(f"Stats update error: {e}")

    def _update_ui(self, stats):
        try:
            file_size = stats.get('file_size', 0)
            bytes_transferred = stats.get('bytes_transferred', 0)
            pct = (bytes_transferred / file_size * 100) if file_size > 0 else 0
            
            speed_mb = stats.get('throughput', 0) / (1024 * 1024)
            bandwidth_mbps = stats.get('bandwidth', 0) / 1_000_000
            efficiency = stats.get('efficiency', 0)
            time_remaining = stats.get('time_remaining', 0)
            rtt = stats.get('rtt', 0)
            
            # Update progress bars
            self.sender_progress['value'] = pct
            self.receiver_progress['value'] = pct
            
            # Update labels with color coding
            time_color = "#008000" if time_remaining < 10 else "#cc6600" if time_remaining < 30 else "#cc0000"
            rtt_color = "#008000" if rtt < 50 else "#cc6600" if rtt < 200 else "#cc0000"
            speed_color = "#008000" if speed_mb > 10 else "#cc6600" if speed_mb > 1 else "#cc0000"
            eff_color = "#008000" if efficiency > 80 else "#cc6600" if efficiency > 50 else "#cc0000"
            
            self.time_label.config(text=f"Time: {stats.get('time_elapsed', 0):.1f}s")
            self.remaining_label.config(text=f"Remaining: {time_remaining:.1f}s")
            self.throughput_label.config(text=f"Speed: {speed_mb:.2f} MB/s", foreground=speed_color)
            self.bandwidth_label.config(text=f"Bandwidth: {bandwidth_mbps:.2f} Mbps")
            self.rtt_label.config(text=f"RTT: {rtt:.1f} ms", foreground=rtt_color)
            self.efficiency_label.config(text=f"Efficiency: {efficiency:.1f}%", foreground=eff_color)
            
        except Exception as e:
            print(f"UI update error: {e}")

    def _append_graph_point(self, stats):
        try:
            t = stats.get("time_elapsed", 0.0)
            rtt = stats.get("rtt", 0.0)
            tp_mb_s = stats.get("throughput", 0.0) / (1024 * 1024)
            bandwidth_mbps = stats.get("bandwidth", 0.0) / 1_000_000
            efficiency = stats.get("efficiency", 0.0)
            
            self.time_deque.append(t)
            self.rtt_deque.append(rtt)
            self.tp_deque.append(tp_mb_s)
            self.bandwidth_deque.append(bandwidth_mbps)
            self.efficiency_deque.append(efficiency)
            
            self._trim_history_window()
        except Exception as e:
            print(f"Graph point error: {e}")

    def _trim_history_window(self):
        if not self.time_deque:
            return
        newest = self.time_deque[-1]
        while self.time_deque and (newest - self.time_deque[0]) > self.max_history_seconds:
            self.time_deque.popleft()
            self.rtt_deque.popleft()
            self.tp_deque.popleft()
            self.bandwidth_deque.popleft()
            self.efficiency_deque.popleft()

    def _update_graphs(self):
        try:
            if not self.time_deque:
                return
                
            xs = list(self.time_deque)
            self.line_rtt.set_data(xs, list(self.rtt_deque))
            self.line_tp.set_data(xs, list(self.tp_deque))
            self.line_bw.set_data(xs, list(self.bandwidth_deque))
            self.line_eff.set_data(xs, list(self.efficiency_deque))
            
            for ax in [self.ax_rtt, self.ax_tp, self.ax_bw, self.ax_eff]:
                ax.relim()
                ax.autoscale_view()
            
            # Set consistent x-axis limits
            x_min = max(0.0, xs[-1] - self.max_history_seconds) if xs else 0
            x_max = xs[-1] + 1.0 if xs else 10
            for ax in [self.ax_rtt, self.ax_tp, self.ax_bw, self.ax_eff]:
                ax.set_xlim(x_min, x_max)
                    
            self.canvas.draw_idle()
        except Exception as e:
            print(f"Graph update error: {e}")

    def _live_update_graph(self):
        try:
            if self.transfer_active:
                self._update_graphs()
            self.live_update_id = self.root.after(400, self._live_update_graph)
        except Exception as e:
            self.live_update_id = self.root.after(400, self._live_update_graph)

    def _reset_graph_history(self):
        self.time_deque.clear()
        self.rtt_deque.clear()
        self.tp_deque.clear()
        self.bandwidth_deque.clear()
        self.efficiency_deque.clear()
        
        for line in [self.line_rtt, self.line_tp, self.line_bw, self.line_eff]:
            line.set_data([], [])
            
        for ax in [self.ax_rtt, self.ax_tp, self.ax_bw, self.ax_eff]:
            ax.relim()
            ax.autoscale_view()
            
        self.canvas.draw_idle()

    def __del__(self):
        if self.live_update_id:
            self.root.after_cancel(self.live_update_id)

if __name__ == "__main__":
    root = tk.Tk()
    app = FileTransferApp(root)
    
    def on_closing():
        if app.live_update_id:
            root.after_cancel(app.live_update_id)
        app.stop_clumsy()
        root.destroy()
    
    root.protocol("WM_DELETE_WINDOW", on_closing)
    root.mainloop()