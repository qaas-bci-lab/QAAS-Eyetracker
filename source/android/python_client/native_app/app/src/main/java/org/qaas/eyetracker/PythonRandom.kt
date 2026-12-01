package org.qaas.eyetracker

import java.math.BigInteger
import java.security.MessageDigest

/** CPython 3.12 random.Random: MT19937 plus integer/string version-2 seeds.
 * Never substitute java.util.Random: rejection sampling and consumption order
 * are part of the already frozen PC acquisition protocol.
 */
class PythonRandom(seed: BigInteger) {
    private val state = LongArray(624)
    private var index = 624
    private val mask = 0xffffffffL

    constructor(seed: Long) : this(BigInteger.valueOf(seed))
    constructor(seed: String) : this(stringSeed(seed))

    init {
        val value = seed.abs()
        val key = LongArray(maxOf(1,(value.bitLength()+31)/32)) { position ->
            value.shiftRight(position*32).and(BigInteger("ffffffff",16)).toLong()
        }
        state[0]=19650218L
        for(i in 1 until 624) state[i]=(1812433253L*(state[i-1] xor (state[i-1] ushr 30))+i) and mask
        var i=1; var j=0
        repeat(maxOf(624,key.size)) {
            state[i]=((state[i] xor ((state[i-1] xor (state[i-1] ushr 30))*1664525L))+key[j]+j) and mask
            i++;j++
            if(i>=624){state[0]=state[623];i=1}
            if(j>=key.size)j=0
        }
        repeat(623) {
            state[i]=((state[i] xor ((state[i-1] xor (state[i-1] ushr 30))*1566083941L))-i) and mask
            i++;if(i>=624){state[0]=state[623];i=1}
        }
        state[0]=0x80000000L
    }

    private fun nextUInt32():Long {
        if(index>=624) {
            for(i in 0 until 624) {
                val value=(state[i] and 0x80000000L) or (state[(i+1)%624] and 0x7fffffffL)
                state[i]=state[(i+397)%624] xor (value ushr 1) xor (if(value and 1L != 0L)0x9908b0dfL else 0L)
            }
            index=0
        }
        var value=state[index++]
        value=value xor (value ushr 11)
        value=value xor ((value shl 7) and 0x9d2c5680L)
        value=value xor ((value shl 15) and 0xefc60000L)
        value=value xor (value ushr 18)
        return value and mask
    }

    fun random():Double = ((nextUInt32() ushr 5)*67108864.0+(nextUInt32() ushr 6))/9007199254740992.0
    fun uniform(low:Double,high:Double):Double = low+(high-low)*random()
    fun getRandBits(bits:Int):BigInteger {
        require(bits>=0)
        if(bits==0)return BigInteger.ZERO
        var result=BigInteger.ZERO
        var remaining=bits;var shift=0
        while(remaining>0) {
            val take=minOf(32,remaining)
            val word=nextUInt32() ushr (32-take)
            result=result.or(BigInteger.valueOf(word).shiftLeft(shift))
            remaining-=take;shift+=32
        }
        return result
    }
    fun randBelow(bound:Int):Int {
        require(bound>0)
        val bits=32-Integer.numberOfLeadingZeros(bound)
        var value:Long
        do {value=nextUInt32() ushr (32-bits)}while(value>=bound)
        return value.toInt()
    }
    fun randint(low:Int,high:Int):Int {
        require(high>=low && high.toLong()-low<Int.MAX_VALUE)
        return low+randBelow(high-low+1)
    }
    fun <T> choice(values:List<T>):T = values[randBelow(values.size)]
    fun <T> shuffle(values:MutableList<T>) {
        for(i in values.lastIndex downTo 1){val j=randBelow(i+1);val old=values[i];values[i]=values[j];values[j]=old}
    }
    /** PC uses sample(points,len(points)), which always selects the pool branch. */
    fun <T> sampleAll(values:List<T>):MutableList<T> {
        val pool=values.toMutableList();val result=mutableListOf<T>()
        for(i in pool.indices){val j=randBelow(pool.size-i);result.add(pool[j]);pool[j]=pool[pool.lastIndex-i]}
        return result
    }
    companion object {
        private fun stringSeed(value:String):BigInteger {
            val bytes=value.toByteArray(Charsets.UTF_8)
            return BigInteger(1,bytes+MessageDigest.getInstance("SHA-512").digest(bytes))
        }
    }
}
