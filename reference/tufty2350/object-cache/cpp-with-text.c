// Runs the preprocessor for ccache (CCACHE_PREFIX_CPP) and appends a digest of
// the text of every file it read.
//
// ccache's preprocessor mode keys an object on the preprocessed tokens and
// their line numbers. Preprocessing drops comments and collapses spaces, so
// two sources that differ only there get the same key, while the compiler
// records the column of each token in the debug information. Reusing the
// object would then give an ELF that differs from a cold build. With this
// digest in the hashed output, such a change is a miss.
//
// Lines that hold a preprocessor directive are left out of the digest. What a
// directive does is already visible in the preprocessed output, and the debug
// information gives a macro's tokens the position of its use. This is what
// lets an image reuse objects although its board name, a #define in
// mpconfigboard.h that every MicroPython file includes, is its own.
#define _GNU_SOURCE
#define XXH_INLINE_ALL
#include <errno.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/wait.h>
#include <unistd.h>
#include <xxhash.h>

static void die(const char *what) {
    fprintf(stderr, "cpp-with-text: %s: %s\n", what, strerror(errno));
    exit(1);
}

struct buffer {
    char *data;
    size_t size;
};

static struct buffer read_all(FILE *in, const char *name) {
    struct buffer b = {0};
    size_t room = 0;
    for (;;) {
        if (b.size == room) {
            room = room ? room * 2 : 1 << 16;
            b.data = realloc(b.data, room);
            if (b.data == NULL) {
                die("realloc");
            }
        }
        size_t n = fread(b.data + b.size, 1, room - b.size, in);
        if (n == 0) {
            break;
        }
        b.size += n;
    }
    if (ferror(in)) {
        die(name);
    }
    return b;
}

// The digest of a file without its directive lines and their continuations.
static void print_text_digest(const char *path) {
    FILE *in = fopen(path, "rb");
    if (in == NULL) {
        die(path);
    }
    struct buffer b = read_all(in, path);
    fclose(in);

    XXH3_state_t *state = XXH3_createState();
    if (state == NULL || XXH3_128bits_reset(state) != XXH_OK) {
        die("XXH3");
    }
    const char *p = b.data;
    const char *end = b.data + b.size;
    bool continues = false;
    while (p < end) {
        const char *eol = memchr(p, '\n', end - p);
        const char *next = eol ? eol + 1 : end;
        const char *first = p;
        while (first < next && (*first == ' ' || *first == '\t')) {
            first++;
        }
        if (continues || (first < next && *first == '#')) {
            const char *last = next;
            while (last > p && (last[-1] == '\n' || last[-1] == '\r')) {
                last--;
            }
            continues = last > p && last[-1] == '\\';
        } else {
            XXH3_128bits_update(state, p, next - p);
        }
        p = next;
    }
    XXH128_canonical_t digest;
    XXH128_canonicalFromHash(&digest, XXH3_128bits_digest(state));
    printf("text ");
    for (size_t i = 0; i < sizeof digest.digest; i++) {
        printf("%02x", digest.digest[i]);
    }
    putchar('\n');
    XXH3_freeState(state);
    free(b.data);
}

int main(int argc, char **argv) {
    if (argc < 2) {
        fputs("usage: cpp-with-text COMPILER [ARGS]\n", stderr);
        return 2;
    }
    int fd[2];
    if (pipe(fd) != 0) {
        die("pipe");
    }
    pid_t child = fork();
    if (child < 0) {
        die("fork");
    }
    if (child == 0) {
        dup2(fd[1], STDOUT_FILENO);
        close(fd[0]);
        close(fd[1]);
        execvp(argv[1], argv + 1);
        die(argv[1]);
    }
    close(fd[1]);
    FILE *in = fdopen(fd[0], "rb");
    if (in == NULL) {
        die("fdopen");
    }
    struct buffer out = read_all(in, "preprocessor output");
    fclose(in);
    int status;
    if (waitpid(child, &status, 0) != child) {
        die("waitpid");
    }
    if (!WIFEXITED(status)) {
        return 1;
    }
    if (WEXITSTATUS(status) != 0) {
        return WEXITSTATUS(status);
    }
    fwrite(out.data, 1, out.size, stdout);

    // Every file the preprocessor entered has a line marker: # LINE "PATH" FLAGS
    char **seen = NULL;
    size_t seen_count = 0;
    const char *end = out.data + out.size;
    for (const char *p = out.data; p < end;) {
        const char *eol = memchr(p, '\n', end - p);
        const char *next = eol ? eol + 1 : end;
        const char *line = p;
        p = next;
        if (next - line < 4 || line[0] != '#' || line[1] != ' ' || line[2] < '0' || line[2] > '9') {
            continue;
        }
        const char *open = memchr(line, '"', next - line);
        const char *close = memrchr(line, '"', next - line);
        if (open == NULL || close == open) {
            continue;
        }
        size_t length = close - open - 1;
        // <built-in>, <command-line>, and the working directory, "DIR//".
        if (length == 0 || open[1] == '<' || close[-1] == '/') {
            continue;
        }
        if (memchr(open + 1, '\\', length) != NULL) {
            fputs("cpp-with-text: escaped file name\n", stderr);
            return 1;
        }
        bool known = false;
        // The file being returned to is usually a recent one.
        for (size_t i = seen_count; i > 0 && !known; i--) {
            known = strlen(seen[i - 1]) == length && memcmp(seen[i - 1], open + 1, length) == 0;
        }
        if (known) {
            continue;
        }
        seen = reallocarray(seen, seen_count + 1, sizeof *seen);
        char *path = strndup(open + 1, length);
        if (seen == NULL || path == NULL) {
            die("realloc");
        }
        seen[seen_count++] = path;
        print_text_digest(path);
    }
    if (fflush(stdout) != 0) {
        die("stdout");
    }
    return 0;
}
