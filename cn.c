#define _CRT_SECURE_NO_WARNINGS
#include <stdio.h>
#include <stdlib.h>
#include <stdint.h>
#include <inttypes.h>
#include <string.h>
#include <time.h>
#include <math.h>

#include <winsock2.h>
#include <ws2tcpip.h>
#include <windows.h>

#pragma comment(lib, "Ws2_32.lib")

#define BUFFER_SIZE 16384
#define DEFAULT_PORT 8888
#define PROGRESS_INTERVAL_MS 200
#define RTT_SAMPLE_INTERVAL_SEC 5

/* Helper function to receive exact number of bytes */
static int recv_all(SOCKET sock, char *buffer, int length) {
    int total_received = 0;
    while (total_received < length) {
        int received = recv(sock, buffer + total_received, length - total_received, 0);
        if (received <= 0) {
            return -1; // Error or connection closed
        }
        total_received += received;
    }
    return total_received;
}

/* 64-bit big-endian helpers */
static uint64_t htobe64_u(uint64_t x) {
    uint32_t hi = (uint32_t)(x >> 32);
    uint32_t lo = (uint32_t)(x & 0xffffffffu);
    hi = htonl(hi);
    lo = htonl(lo);
    return ((uint64_t)lo << 32) | hi;
}

static uint64_t be64toh_u(uint64_t x) {
    uint32_t hi = (uint32_t)(x >> 32);
    uint32_t lo = (uint32_t)(x & 0xffffffffu);
    hi = ntohl(hi);
    lo = ntohl(lo);
    return ((uint64_t)lo << 32) | hi;
}

/* high-resolution timer */
static double now_seconds(void) {
    static LARGE_INTEGER freq = {0};
    LARGE_INTEGER t;
    if (freq.QuadPart == 0) QueryPerformanceFrequency(&freq);
    QueryPerformanceCounter(&t);
    return (double)t.QuadPart / (double)freq.QuadPart;
}

/* Quick RTT probe (connect and close) */
static double measure_rtt(const char *ip, int port, int traffic_active, int traffic_delay_ms) {
    double start = now_seconds();
    SOCKET s = socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
    if (s == INVALID_SOCKET) return traffic_active ? 150.0 : 1.0;

    struct sockaddr_in addr;
    addr.sin_family = AF_INET;
    addr.sin_port = htons((unsigned short)port);
    addr.sin_addr.s_addr = inet_addr(ip);

    DWORD timeout_ms = 1000;
    setsockopt(s, SOL_SOCKET, SO_RCVTIMEO, (const char*)&timeout_ms, sizeof(timeout_ms));
    setsockopt(s, SOL_SOCKET, SO_SNDTIMEO, (const char*)&timeout_ms, sizeof(timeout_ms));

    int r = connect(s, (struct sockaddr*)&addr, sizeof(addr));
    closesocket(s);
    double end = now_seconds();
    double rtt_ms;
    if (r == 0) {
        rtt_ms = (end - start) * 1000.0;
        if (traffic_active) rtt_ms += (double)traffic_delay_ms;
        else {
            if (rtt_ms < 0.1) rtt_ms = 0.1;
            if (rtt_ms > 10000.0) rtt_ms = 10.0;
        }
    } else {
        rtt_ms = traffic_active ? 150.0 : 1.0;
    }
    return rtt_ms;
}

/* Enhanced traffic simulation with bandwidth control */
static void simulate_traffic(int traffic_delay_ms, int bytes_sent, double *last_chunk_time) {
    if (traffic_delay_ms > 0) {
        double current_time = now_seconds();
        
        // More realistic bandwidth calculation
        double target_bandwidth_mbps = 100.0 / (1.0 + (traffic_delay_ms / 50.0));
        if (target_bandwidth_mbps < 0.5) target_bandwidth_mbps = 0.5;
        
        double target_bandwidth_bps = target_bandwidth_mbps * 125000.0; // Mbps to bytes/sec
        double expected_time = ((double)bytes_sent * 8.0) / target_bandwidth_bps;
        double actual_time = current_time - *last_chunk_time;
        
        if (expected_time > actual_time) {
            DWORD sleep_ms = (DWORD)((expected_time - actual_time) * 1000.0);
            if (sleep_ms > 0 && sleep_ms < 1000) {
                Sleep(sleep_ms);
            }
        }
        *last_chunk_time = now_seconds();
    }
}

/* Print JSON progress line */
static void print_stats_json(uint64_t file_size, uint64_t bytes, double start, double now,
        double rtt_ms, int transfer_complete, int traffic_active, double bandwidth_utilization)
{
    double elapsed = now - start;
    double throughput = elapsed > 0.0 ? ((double)bytes) / elapsed : 0.0; /* bytes/sec */
    double bandwidth = throughput * 8.0; /* bits/sec */
    double time_remaining = 0.0;
    
    if (bytes > 0 && file_size > 0) {
        double progress = (double)bytes / (double)file_size;
        if (progress > 0.0) {
            double total_est = elapsed / progress;
            time_remaining = total_est - elapsed;
            if (time_remaining < 0.0) time_remaining = 0.0;
        }
    }
    
    // Calculate efficiency
    double efficiency = 0.0;
    if (bandwidth > 0 && bandwidth_utilization > 0) {
        efficiency = (bandwidth / bandwidth_utilization) * 100.0;
        if (efficiency > 100.0) efficiency = 100.0;
    }
    
    printf("{\"file_size\":%" PRIu64 ",\"bytes_transferred\":%" PRIu64 ","
           "\"time_elapsed\":%.3f,\"time_remaining\":%.3f,"
           "\"throughput\":%.3f,\"bandwidth\":%.3f,"
           "\"rtt\":%.3f,\"transfer_complete\":%s,\"traffic_active\":%s,"
           "\"bandwidth_utilization\":%.3f,\"efficiency\":%.3f}\n",
           file_size, bytes,
           elapsed, time_remaining,
           throughput, bandwidth,
           rtt_ms,
           transfer_complete ? "true" : "false",
           traffic_active ? "true" : "false",
           bandwidth_utilization,
           efficiency);
    fflush(stdout);
}

/* Sender */
static int run_sender(const char *file_path, const char *ip, int port, int traffic_delay_ms) {
    FILE *f = fopen(file_path, "rb");
    if (!f) {
        fprintf(stderr, "ERR: cannot open file: %s\n", file_path);
        return 1;
    }
    fseek(f, 0, SEEK_END);
    uint64_t file_size = (uint64_t)ftell(f);
    fseek(f, 0, SEEK_SET);

    SOCKET sock = socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
    if (sock == INVALID_SOCKET) { fclose(f); return 1; }

    struct sockaddr_in addr;
    addr.sin_family = AF_INET;
    addr.sin_port = htons((unsigned short)port);
    addr.sin_addr.s_addr = inet_addr(ip);

    if (connect(sock, (struct sockaddr*)&addr, sizeof(addr)) != 0) {
        fprintf(stderr, "ERR: connect failed (code %d)\n", WSAGetLastError());
        closesocket(sock); fclose(f); return 1;
    }

    /* send metadata */
    const char *basename = strrchr(file_path, '\\');
    if (!basename) basename = strrchr(file_path, '/');
    basename = basename ? basename + 1 : file_path;
    uint16_t name_len = (uint16_t)strlen(basename);

    uint64_t be_size = htobe64_u(file_size);
    if (send(sock, (const char*)&be_size, 8, 0) != 8) { closesocket(sock); fclose(f); return 1; }
    uint16_t be_nlen = htons(name_len);
    if (send(sock, (const char*)&be_nlen, 2, 0) != 2) { closesocket(sock); fclose(f); return 1; }
    if (send(sock, basename, name_len, 0) != name_len) { closesocket(sock); fclose(f); return 1; }

    uint64_t bytes_sent = 0;
    double t_start = now_seconds();
    double t_last_rtt = t_start;
    double t_last_progress = t_start - 1.0;
    double last_chunk_time = t_start;
    double rtt_ms = measure_rtt(ip, port, traffic_delay_ms>0, traffic_delay_ms);
    
    // Calculate target bandwidth utilization
    double bandwidth_utilization = 0.0;
    if (traffic_delay_ms > 0) {
        bandwidth_utilization = 100.0 / (1.0 + (traffic_delay_ms / 50.0)) * 1000000.0; // in bps
        if (bandwidth_utilization < 500000.0) bandwidth_utilization = 500000.0;
    } else {
        bandwidth_utilization = 100000000.0; // 100 Mbps default
    }

    unsigned char buffer[BUFFER_SIZE];
    size_t rn;
    while ((rn = fread(buffer, 1, BUFFER_SIZE, f)) > 0) {
        int wn = send(sock, (const char*)buffer, (int)rn, 0);
        if (wn <= 0) break;
        bytes_sent += (uint64_t)wn;

        /* Enhanced traffic simulation */
        simulate_traffic(traffic_delay_ms, wn, &last_chunk_time);

        double t_now = now_seconds();
        if (t_now - t_last_rtt >= RTT_SAMPLE_INTERVAL_SEC) {
            rtt_ms = measure_rtt(ip, port, traffic_delay_ms>0, traffic_delay_ms);
            t_last_rtt = t_now;
        }
        if ((t_now - t_last_progress) * 1000.0 >= PROGRESS_INTERVAL_MS || bytes_sent == file_size) {
            print_stats_json(file_size, bytes_sent, t_start, t_now, rtt_ms, bytes_sent >= file_size, traffic_delay_ms>0, bandwidth_utilization);
            t_last_progress = t_now;
        }
    }

    double t_end = now_seconds();
    print_stats_json(file_size, bytes_sent, t_start, t_end, rtt_ms, bytes_sent >= file_size, traffic_delay_ms>0, bandwidth_utilization);

    closesocket(sock);
    fclose(f);
    return 0;
}

/* Receiver */
static int run_receiver(int port, const char *outdir, int traffic_delay_ms) {
    SOCKET listen_sock = socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
    if (listen_sock == INVALID_SOCKET) return 1;
    int opt = 1;
    setsockopt(listen_sock, SOL_SOCKET, SO_REUSEADDR, (const char*)&opt, sizeof(opt));

    struct sockaddr_in addr;
    addr.sin_family = AF_INET;
    addr.sin_port = htons((unsigned short)port);
    addr.sin_addr.s_addr = INADDR_ANY;

    if (bind(listen_sock, (struct sockaddr*)&addr, sizeof(addr)) != 0) { closesocket(listen_sock); return 1; }
    if (listen(listen_sock, 1) != 0) { closesocket(listen_sock); return 1; }

    struct sockaddr_in peer;
    int plen = sizeof(peer);
    SOCKET conn = accept(listen_sock, (struct sockaddr*)&peer, &plen);
    if (conn == INVALID_SOCKET) { closesocket(listen_sock); return 1; }

    /* read metadata */
    uint8_t sizebuf[8];
    int r = recv_all(conn, (char*)sizebuf, 8);  // Use recv_all instead of MSG_WAITALL
    if (r != 8) { closesocket(conn); closesocket(listen_sock); return 1; }
    uint64_t be_size;
    memcpy(&be_size, sizebuf, 8);
    uint64_t file_size = be64toh_u(be_size);

    uint8_t nlenbuf[2];
    r = recv_all(conn, (char*)nlenbuf, 2);  // Use recv_all instead of MSG_WAITALL
    if (r != 2) { closesocket(conn); closesocket(listen_sock); return 1; }
    uint16_t be_nlen;
    memcpy(&be_nlen, nlenbuf, 2);
    uint16_t name_len = ntohs(be_nlen);
    char namebuf[1024];
    if (name_len >= sizeof(namebuf)) name_len = sizeof(namebuf)-1;
    r = recv_all(conn, namebuf, name_len);  // Use recv_all instead of MSG_WAITALL
    if (r != name_len) { closesocket(conn); closesocket(listen_sock); return 1; }
    namebuf[name_len] = '\0';

    char outpath[MAX_PATH];
    snprintf(outpath, sizeof(outpath), "%s\\received_%s", outdir, namebuf);
    FILE *outf = fopen(outpath, "wb");
    if (!outf) { closesocket(conn); closesocket(listen_sock); return 1; }

    uint64_t bytes_recv = 0;
    double t_start = now_seconds();
    double t_last_rtt = t_start;
    double t_last_progress = t_start;
    double rtt_ms = measure_rtt("127.0.0.1", port, traffic_delay_ms>0, traffic_delay_ms);
    double bandwidth_utilization = traffic_delay_ms > 0 ? 
        (100.0 / (1.0 + (traffic_delay_ms / 50.0)) * 1000000.0) : 100000000.0;

    unsigned char buffer[BUFFER_SIZE];
    while (bytes_recv < file_size) {
        int rn = recv(conn, (char*)buffer, BUFFER_SIZE, 0);
        if (rn <= 0) break;
        size_t wn = fwrite(buffer, 1, rn, outf);
        if (wn != (size_t)rn) break;
        bytes_recv += (uint64_t)rn;

        if (now_seconds() - t_last_rtt >= RTT_SAMPLE_INTERVAL_SEC) {
            rtt_ms = measure_rtt("127.0.0.1", port, traffic_delay_ms>0, traffic_delay_ms);
            t_last_rtt = now_seconds();
        }
        double t_now = now_seconds();
        if ((t_now - t_last_progress) * 1000.0 >= PROGRESS_INTERVAL_MS || bytes_recv == file_size) {
            print_stats_json(file_size, bytes_recv, t_start, t_now, rtt_ms, bytes_recv >= file_size, traffic_delay_ms>0, bandwidth_utilization);
            t_last_progress = t_now;
        }
    }

    double t_end = now_seconds();
    print_stats_json(file_size, bytes_recv, t_start, t_end, rtt_ms, bytes_recv >= file_size, traffic_delay_ms>0, bandwidth_utilization);

    fclose(outf);
    closesocket(conn);
    closesocket(listen_sock);

    /* print saved path on stderr so Python can detect it */
    fprintf(stderr, "SAVED:%s\n", outpath);
    fflush(stderr);
    return 0;
}

int main(int argc, char **argv) {
    WSADATA wsa;
    if (WSAStartup(MAKEWORD(2,2), &wsa) != 0) {
        fprintf(stderr, "Failed to init Winsock\n");
        return 1;
    }

    if (argc < 2) {
        fprintf(stderr, "Usage: --send|--recv [options]\n");
        WSACleanup();
        return 1;
    }
    int is_send = 0, is_recv = 0;
    const char *file_path = NULL;
    const char *ip = "127.0.0.1";
    int port = DEFAULT_PORT;
    int traffic_ms = 0;
    const char *outdir = ".";
    for (int i = 1; i < argc; ++i) {
        if (strcmp(argv[i], "--send") == 0) is_send = 1;
        else if (strcmp(argv[i], "--recv") == 0) is_recv = 1;
        else if (strcmp(argv[i], "--file") == 0 && i+1 < argc) file_path = argv[++i];
        else if (strcmp(argv[i], "--ip") == 0 && i+1 < argc) ip = argv[++i];
        else if (strcmp(argv[i], "--port") == 0 && i+1 < argc) port = atoi(argv[++i]);
        else if (strcmp(argv[i], "--traffic") == 0 && i+1 < argc) traffic_ms = atoi(argv[++i]);
        else if (strcmp(argv[i], "--outdir") == 0 && i+1 < argc) outdir = argv[++i];
    }

    int ret = 1;
    if (is_send) {
        if (!file_path) { fprintf(stderr, "ERR: --file required\n"); ret = 1; }
        else ret = run_sender(file_path, ip, port, traffic_ms);
    } else if (is_recv) {
        ret = run_receiver(port, outdir, traffic_ms);
    } else {
        fprintf(stderr, "ERR: specify --send or --recv\n");
        ret = 1;
    }

    WSACleanup();
    return ret;
}