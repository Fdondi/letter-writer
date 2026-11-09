package io.github.fdondi.letterwriter.pipeline

import io.github.fdondi.letterwriter.core.Json
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import java.io.File

/**
 * Letters of desktop-pipeline jobs that are not open right now, one file per job
 * (`<dir>/<job id>.json`). Opening another job parks the open one here and brings its own back,
 * so nothing done on the phone is replaced.
 */
class BatchStash(private val dir: File) {
    private val lock = Mutex()
    private val _ids = MutableStateFlow(scan())

    /** Jobs with a parked letter. */
    val ids: StateFlow<Set<String>> = _ids.asStateFlow()

    private fun scan(): Set<String> =
        dir.listFiles { f -> f.isFile && f.name.endsWith(SUFFIX) }
            ?.map { decode(it.name.removeSuffix(SUFFIX)) }
            ?.toSet()
            .orEmpty()

    private fun file(id: String) = dir.resolve(encode(id) + SUFFIX)

    suspend fun save(session: WorkSession) {
        val id = session.opportunityId ?: return
        lock.withLock {
            withContext(Dispatchers.IO) {
                dir.mkdirs()
                val tmp = dir.resolve(encode(id) + ".tmp")
                tmp.writeText(Json.codec.encodeToString(WorkSession.serializer(), session))
                if (!tmp.renameTo(file(id))) {
                    file(id).delete()
                    tmp.renameTo(file(id))
                }
            }
            _ids.value = _ids.value + id
        }
    }

    /** The parked letter of job [id]; null when there is none or it can't be read. */
    suspend fun load(id: String): WorkSession? = lock.withLock {
        withContext(Dispatchers.IO) {
            val f = file(id)
            if (!f.isFile) return@withContext null
            runCatching { Json.codec.decodeFromString(WorkSession.serializer(), f.readText()) }.getOrNull()
        }
    }

    suspend fun delete(id: String) {
        lock.withLock {
            withContext(Dispatchers.IO) { file(id).delete() }
            _ids.value = _ids.value - id
        }
    }

    companion object {
        private const val SUFFIX = ".json"

        /** Firestore ids are file-safe already; anything else is escaped so it can't leave [dir]. */
        private fun encode(id: String): String = buildString {
            for (c in id) if (c.isLetterOrDigit() || c == '-' || c == '_') append(c) else append("%").append("%04x".format(c.code))
        }

        private fun decode(name: String): String = buildString {
            var i = 0
            while (i < name.length) {
                if (name[i] == '%' && i + 5 <= name.length) {
                    append(name.substring(i + 1, i + 5).toInt(16).toChar())
                    i += 5
                } else {
                    append(name[i++])
                }
            }
        }
    }
}
